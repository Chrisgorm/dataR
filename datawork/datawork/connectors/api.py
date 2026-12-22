"""JSON web APIs, with pagination, auth headers, rate limiting and a page cache.

Every page is written to the run's cache before it is parsed, so a run that
dies on page 900 resumes at page 900 instead of refetching 899 pages (the
same reason 990tools keeps its IRS downloads on disk).

Options:
  records_path  dot path to the list of records ("data.items"); found automatically when omitted
  params        query parameters; headers  request headers (use ${ENV_VAR} for tokens)
  method        GET (default) or POST, with `body` as JSON
  pagination    {style: auto|none|page|offset|cursor|link_header|next_url,
                 page_param, size_param, page_size, start, cursor_param, cursor_path,
                 next_path, max_pages}
  rate_limit_s  seconds to wait between requests
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Iterator

import pandas as pd
import requests

from .base import Connector, Context, Probe, records_frame, scheme
from .files import file_format


def dig(obj: Any, path: str | None) -> Any:
    if not path:
        return obj
    for part in path.split("."):
        if isinstance(obj, list) and part.isdigit():
            obj = obj[int(part)]
        elif isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return None
    return obj


def find_records(payload: Any) -> tuple[str | None, list]:
    """The largest list of objects in the payload, and its dot path."""
    if isinstance(payload, list):
        return None, payload
    best: tuple[str | None, list] = (None, [])

    def walk(obj, prefix, depth):
        nonlocal best
        if depth > 3 or not isinstance(obj, dict):
            return
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else k
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v[:20]):
                if len(v) > len(best[1]):
                    best = (path, v)
            elif isinstance(v, dict):
                walk(v, path, depth + 1)

    walk(payload, "", 0)
    if not best[1] and isinstance(payload, dict):
        return None, [payload]
    return best


TOTAL_KEYS = tuple(f"{p}{k}" for p in ("", "meta.", "pagination.", "paging.", "page_info.", "metadata.")
                   for k in ("total", "total_count", "totalCount", "count", "num_rows", "totalResults",
                             "total_results", "totalItems"))
NEXT_KEYS = ("next", "next_url", "nextUrl", "links.next", "paging.next", "meta.next")
CURSOR_KEYS = ("next_cursor", "nextCursor", "cursor", "meta.next_cursor", "paging.cursors.after",
               "response_metadata.next_cursor", "nextPageToken")


class APIConnector(Connector):
    kind = "api"
    about = "JSON web APIs (REST): paged, authenticated with ${ENV} headers, cached per page"
    examples = ["https://api.github.com/repos/owner/repo/commits",
                "https://data.cityofchicago.org/resource/ijzp-q8t2.json"]

    def __init__(self, uri, options=None, session: requests.Session | None = None):
        super().__init__(uri, options)
        self.session = session or requests.Session()
        # A header whose ${TOKEN} was unset expands to "Bearer ": send none rather than a broken one.
        hdrs = self.options.get("headers") or {}
        self.options["headers"] = {k: v for k, v in hdrs.items()
                                   if str(v).strip() and str(v).strip().lower() not in ("bearer", "token")}

    @classmethod
    def accepts(cls, uri: str) -> bool:
        return scheme(uri) in ("http", "https") and file_format(uri) is None

    # -- http -----------------------------------------------------------------
    def _fetch(self, url: str, params: dict | None, ctx: Context | None) -> tuple[Any, dict]:
        key = hashlib.sha1(json.dumps([url, params, self.options.get("body")], sort_keys=True,
                                      default=str).encode()).hexdigest()[:16]
        path = ctx.cache / "api" / f"{key}.json" if ctx else None
        if path and path.exists():
            saved = json.loads(path.read_text())
            return saved["body"], saved["headers"]
        method = self.options.get("method", "GET").upper()
        for attempt in range(5):
            r = self.session.request(method, url, params=params, timeout=60,
                                     headers=self.options.get("headers") or {},
                                     json=self.options.get("body") if method == "POST" else None)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)))
                continue
            r.raise_for_status()
            break
        else:
            r.raise_for_status()
        body = r.json()
        headers = {"link": r.headers.get("Link", "")}
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"url": url, "params": params, "body": body, "headers": headers}))
        if self.options.get("rate_limit_s"):
            time.sleep(float(self.options["rate_limit_s"]))
        return body, headers

    def _records(self, body: Any) -> list:
        if self.options.get("records_path"):
            recs = dig(body, self.options["records_path"]) or []
            return recs if isinstance(recs, list) else [recs]
        return find_records(body)[1]

    # -- pagination -------------------------------------------------------------
    def detect_pagination(self, body: Any, headers: dict) -> dict:
        if 'rel="next"' in headers.get("link", ""):
            return {"style": "link_header"}
        if isinstance(body, dict):
            for k in NEXT_KEYS:
                v = dig(body, k)
                if isinstance(v, str) and v.startswith("http"):
                    return {"style": "next_url", "next_path": k}
            for k in CURSOR_KEYS:
                if dig(body, k):
                    return {"style": "cursor", "cursor_path": k, "cursor_param": k.split(".")[-1]}
        return {"style": "none"}

    def pages(self, ctx: Context | None) -> Iterator[list]:
        pg = dict(self.options.get("pagination") or {"style": "auto"})
        params = dict(self.options.get("params") or {})
        style = pg.get("style", "auto")
        max_pages = int(pg.get("max_pages", 10_000))
        url = self.uri
        if style in ("page", "offset"):
            if pg.get("size_param"):
                params[pg["size_param"]] = pg.get("page_size", 100)
            n = pg.get("start", 1 if style == "page" else 0)
        body, headers = self._fetch(url, params if style not in ("page", "offset") else
                                    {**params, pg.get("page_param", style): n}, ctx)
        if style == "auto":
            pg = {**pg, **self.detect_pagination(body, headers)}
            style = pg["style"]
        count = 0
        while True:
            recs = self._records(body)
            yield recs
            count += 1
            if count >= max_pages or not recs:
                return
            if style == "none":
                return
            if style == "link_header":
                nxt = _link_next(headers.get("link", ""))
                if not nxt:
                    return
                body, headers = self._fetch(nxt, None, ctx)
            elif style == "next_url":
                nxt = dig(body, pg["next_path"])
                if not nxt:
                    return
                body, headers = self._fetch(nxt, None, ctx)
            elif style == "cursor":
                cur = dig(body, pg["cursor_path"])
                if not cur:
                    return
                body, headers = self._fetch(url, {**params, pg.get("cursor_param", "cursor"): cur}, ctx)
            elif style in ("page", "offset"):
                n += 1 if style == "page" else len(recs)
                body, headers = self._fetch(url, {**params, pg.get("page_param", style): n}, ctx)
            else:
                raise ValueError(f"unknown pagination style {style}")

    # -- connector ----------------------------------------------------------------
    def probe(self, ctx: Context) -> Probe:
        params = dict(self.options.get("params") or {})
        body, headers = self._fetch(self.uri, params or None, ctx)
        path, recs = (self.options.get("records_path"), self._records(body)) \
            if self.options.get("records_path") else find_records(body)
        pr = Probe(kind="api")
        df = records_frame(recs[:200])
        pr.preview = df
        pr.columns = [(c, str(t)) for c, t in df.dtypes.items()]
        if path:
            pr.notes.append(f"records found at '{path}'")
            self.options.setdefault("records_path", path)
        for k in TOTAL_KEYS:
            v = dig(body, k) if isinstance(body, dict) else None
            if isinstance(v, int) and v >= len(recs):
                pr.rows = v
                pr.notes.append(f"total from '{k}'")
                break
        pag = self.detect_pagination(body, headers) if not self.options.get("pagination") else \
            self.options["pagination"]
        pr.notes.append(f"pagination: {pag.get('style')}")
        if pag.get("style") == "none" and pr.rows is None:
            pr.rows, pr.rows_exact = len(recs), True
        if pr.rows and len(df):
            pr.bytes = int(len(json.dumps(recs[:200], default=str)) / min(len(recs), 200) * pr.rows)
        return pr

    def frames(self, ctx: Context) -> Iterator[pd.DataFrame]:
        buf: list = []
        for recs in self.pages(ctx):
            buf.extend(recs)
            if len(buf) >= ctx.chunk_rows:
                yield records_frame(buf)
                buf = []
            if ctx.sample_rows and len(buf) >= ctx.sample_rows:
                break
        if buf:
            yield records_frame(buf)


def _link_next(link: str) -> str | None:
    for part in link.split(","):
        if 'rel="next"' in part:
            return part.split(";")[0].strip().strip("<>")
    return None
