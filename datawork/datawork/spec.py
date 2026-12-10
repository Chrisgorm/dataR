"""The workflow file: one YAML document that replays a run exactly."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import yaml

STEPS = ["ingest", "profile", "clean", "match", "aggregate", "export", "designs", "report"]

DEFAULTS: dict[str, Any] = {
    "name": "dataset",
    "workdir": None,  # defaults to ./datawork_runs/<name>
    "source": {"uri": None, "type": "auto", "options": {}, "base_dir": None},
    "scale": {
        "mode": None,          # small | big
        "sample_rows": None,   # smoke run: cap rows read
        "memory_limit": None,  # e.g. "4GB" (big)
        "threads": None,
        "chunk_rows": 100_000,
        "profile_sample_rows": 200_000,
    },
    "clean": {
        "rename": "snake_case",  # keep | snake_case
        "trim_strings": True,
        "null_tokens": ["", "NA", "N/A", "n/a", "null", "NULL", "None", "-", "--", "?"],
        "casts": {},             # column -> DUCKDB TYPE
        "drop_columns": [],
        "drop_duplicate_rows": True,
        "filters": [],           # SQL WHERE fragments, ANDed
    },
    "match": {
        "mode": "none",          # none | dedupe | reference
        "column": None,
        "method": "fuzzy",       # exact | normalized | fuzzy
        "scorer": "token_sort",  # token_sort | token_set | ratio | wratio
        "threshold": 90,         # 0-100
        "word_guard": True,      # names one whole word apart are never merged, only queued for review
        "review_band": 8,        # scores in [threshold - band, threshold) go to a review queue
        "block_on": [],          # columns that must be equal for two rows to be compared
        "max_block": 5000,
        "reference": None,       # {"uri":..., "column":..., "key":..., "options":{}}
    },
    "aggregate": {
        "group_by": [],
        "measures": [],          # numeric columns
        "aggs": ["count", "sum", "mean", "median", "min", "max"],
        "rank_measure": None,    # percentile rank of each row within its group
        "time_column": None,
        "time_grain": "month",   # day | week | month | quarter | year
        "ratios": [],            # [{"name":..., "numerator":..., "denominator":...}]
        "top_n": 25,
    },
    "outputs": {
        "dir": None,             # defaults to <workdir>/out
        "formats": ["tsv", "parquet", "html"],
        "gzip_tsv": None,        # defaults to True for big
        "partition_by": None,    # big: parquet partition column
        # output designs, after the site's tools: sankey network map trend table report
        "designs": ["table", "report"],
    },
    "designs": {},               # per-design settings, e.g. {"sankey": {"source":..., "target":..., "value":...}}
    "steps": list(STEPS),
}

_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def expand_env(value: Any) -> Any:
    """${VAR} in strings comes from the environment, so secrets stay out of the file."""
    if isinstance(value, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    return value


def slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").lower()
    return s[:60] or "dataset"


def normalize(spec: dict) -> dict:
    spec = deep_merge(DEFAULTS, spec)
    if not spec["source"].get("uri"):
        raise ValueError("source.uri is required")
    if spec["name"] in (None, "", "dataset"):
        spec["name"] = slug(Path(str(spec["source"]["uri"]).split("?")[0].rstrip("/")).stem or "dataset")
    if not spec["workdir"]:
        spec["workdir"] = str(Path("datawork_runs") / spec["name"])
    if not spec["outputs"]["dir"]:
        spec["outputs"]["dir"] = str(Path(spec["workdir"]) / "out")
    unknown = [s for s in spec["steps"] if s not in STEPS]
    if unknown:
        raise ValueError(f"unknown steps {unknown}; known: {STEPS}")
    return spec


def absolutize(uri: str, base: str | None) -> str:
    """Relative paths in a workflow mean relative to where it was made, not to where it is replayed."""
    if not base or not uri:
        return uri
    for prefix in ("sqlite:///", "duckdb:///"):
        if uri.startswith(prefix) and not uri[len(prefix):].startswith("/"):
            return prefix + str(Path(base) / uri[len(prefix):])
    if "://" in uri or uri.startswith(("sql:", "py:", "/", "~")):
        return uri
    return str(Path(base) / uri)


def load(path: str | Path) -> dict:
    with open(path) as fh:
        raw = yaml.safe_load(fh) or {}
    return normalize(raw)


def dump(spec: dict, path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        yaml.safe_dump(spec, fh, sort_keys=False, default_flow_style=False)


def step_hash(spec: dict, step: str) -> str:
    """What a step depends on. A changed hash makes a resumed run redo that step and later ones."""
    deps = {
        "ingest": [spec["source"], {k: spec["scale"].get(k) for k in ("sample_rows", "chunk_rows")}],
        "profile": [spec["scale"].get("profile_sample_rows")],
        "clean": [spec["clean"]],
        "match": [spec["match"]],
        "aggregate": [spec["aggregate"]],
        "export": [{k: v for k, v in spec["outputs"].items() if k != "designs"}],
        "designs": [spec["outputs"].get("designs"), spec.get("designs")],
        "report": [],
    }[step]
    return hashlib.sha1(json.dumps(deps, sort_keys=True, default=str).encode()).hexdigest()[:12]
