#!/usr/bin/env python3
"""make_release.py - Package the export step's TSVs as a versioned, citable release.

    python make_release.py --years 2024 2024                 # build releases/<version>/
    python make_release.py --years 2024 2024 --publish OWNER/REPO   # also a GitHub release

A release is a folder named for its tax years and build date, holding:

  <type>_latest.tsv.gz   the export TSVs, gzipped
  manifest.json          what is in it and how old each input is (see below)
  README.md              the same, for people, with how to cite a row

The manifest's as_of block is the point of this: for every input it records the
date the data describes, not the date the pipeline happened to run.

  irs_990_xml   each IRS bulk ZIP, with the newest file timestamp inside it (when
                the IRS built it), its size and sha256, and the filings it held
  irs_bmf       each eo*.csv.gz Business Master File extract and its timestamp
  geocoding     how many addresses were matched, and by what

The run refuses to build a release whose exports are older than the database, or
that is missing the citation columns, unless --force is given.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

import duckdb

import paths
from db_open import open_db
from export_processor import CITATION_COLUMNS, FINAL_EXPORTS

SCHEMA_VERSION = 1
# grant_recipients.tsv and the link, signal and review files are working files, not data to cite.
RELEASE_FILES = tuple(FINAL_EXPORTS)
UTC = dt.timezone.utc


def _iso(ts: Optional[float | dt.datetime]) -> Optional[str]:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        ts = dt.datetime.fromtimestamp(ts, UTC)
    elif ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(*args: str) -> Optional[str]:
    try:
        return subprocess.check_output(["git", *args], cwd=paths.TOOLS_DIR, text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _rows(con, sql: str, params=()) -> List[dict]:
    cur = con.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _table_exists(con, name: str) -> bool:
    return bool(con.execute(
        "SELECT COUNT(*) FROM duckdb_tables() WHERE lower(table_name) = lower(?)", [name]
    ).fetchone()[0])


def zip_as_of(path: Path) -> Dict:
    """Newest entry timestamp inside an IRS bulk ZIP: the date the IRS built it."""
    info: Dict = {"present": path.exists()}
    if not path.exists():
        return info
    stat = path.stat()
    info.update(bytes=stat.st_size, file_mtime=_iso(stat.st_mtime), sha256=_sha256(path))
    try:
        with zipfile.ZipFile(path) as zf:
            stamps = [dt.datetime(*i.date_time, tzinfo=UTC) for i in zf.infolist() if not i.is_dir()]
        if stamps:
            info["newest_entry"] = _iso(max(stamps))
            info["oldest_entry"] = _iso(min(stamps))
    except zipfile.BadZipFile as e:
        info["error"] = f"bad zip: {e}"
    return info


def collect_as_of(con, zips_dir: Path, start_year: int, end_year: int) -> Dict:
    as_of: Dict = {}

    zips = _rows(con, """
        SELECT z.filename, z.file_path, z.tax_year, z.status, z.download_date, z.processed_date,
               COUNT(x.xml_id) AS xml_files,
               COUNT(*) FILTER (WHERE x.processed AND COALESCE(x.error_message, 'success') = 'success') AS parsed,
               COUNT(*) FILTER (WHERE COALESCE(x.error_message, 'success') <> 'success') AS failed,
               MIN(x.tax_year) AS min_filing_tax_year, MAX(x.tax_year) AS max_filing_tax_year
        FROM ZipFiles z LEFT JOIN XmlFiles x ON x.zip_id = z.zip_id
        WHERE z.tax_year BETWEEN ? AND ?
        GROUP BY ALL ORDER BY z.tax_year, z.filename
    """, [start_year, end_year])
    for z in zips:
        p = Path(z.pop("file_path") or "")
        if not p.exists():
            p = zips_dir / z["filename"]
        z.update(zip_as_of(p))
        z["download_date"] = _iso(z["download_date"])
        z["processed_date"] = _iso(z["processed_date"])
    newest = [z["newest_entry"] for z in zips if z.get("newest_entry")]
    as_of["irs_990_xml"] = {
        "source": "https://www.irs.gov/charities-non-profits/form-990-series-downloads",
        "as_of": max(newest) if newest else None,
        "zips": zips,
    }

    bmf_files = []
    for gz in sorted((zips_dir / "bmf").glob("eo*.csv.gz")):
        st = gz.stat()
        bmf_files.append({"filename": gz.name, "bytes": st.st_size,
                          "file_mtime": _iso(st.st_mtime), "sha256": _sha256(gz)})
    bmf_rows = 0
    loaded = None
    if _table_exists(con, "IrsBmf"):
        bmf_rows, loaded = con.execute("SELECT COUNT(*), MAX(created_at) FROM IrsBmf").fetchone()
    as_of["irs_bmf"] = {
        "source": "https://www.irs.gov/charities-non-profits/exempt-organizations-business-master-file-extract-eo-bmf",
        "as_of": max((f["file_mtime"] for f in bmf_files), default=None),
        "loaded_at": _iso(loaded),
        "rows": bmf_rows,
        "files": bmf_files,
    }

    if _table_exists(con, "Geocoding"):
        as_of["geocoding"] = {
            "by_status": {r["status"] or "": r["n"] for r in _rows(
                con, "SELECT geocoding_status AS status, COUNT(*) AS n FROM Geocoding GROUP BY 1 ORDER BY 2 DESC")},
        }
    return as_of


def check_exports(final_dir: Path, db_path: Path, force: bool) -> List[str]:
    problems = []
    db_mtime = db_path.stat().st_mtime
    for name in RELEASE_FILES:
        tsv = final_dir / name
        if not tsv.exists():
            problems.append(f"{tsv.name} is missing: run the export step")
            continue
        with open(tsv, encoding="utf-8") as f:
            header = f.readline().rstrip("\n").split("\t")
        missing = [c for c in CITATION_COLUMNS if c not in header]
        if missing:
            problems.append(f"{tsv.name} has no {', '.join(missing)} column: re-run the export step")
        if tsv.stat().st_mtime + 1 < db_mtime:
            problems.append(f"{tsv.name} is older than the database: re-run the export step")
    if problems and not force:
        raise SystemExit("Not releasing:\n  " + "\n  ".join(problems) + "\n(--force to release anyway)")
    return problems


def describe_file(con, tsv: Path) -> Dict:
    """Row count, columns, citation coverage and match types, read from the TSV itself."""
    src = str(tsv).replace("'", "''")
    rel = f"read_csv('{src}', delim='\t', header=true, all_varchar=true, quote='\"')"
    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()]
    rows = con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()[0]
    info: Dict = {"rows": rows, "columns": cols}
    if "object_id" in cols:
        info["rows_with_object_id"] = con.execute(
            f"SELECT COUNT(*) FROM {rel} WHERE NULLIF(object_id, '') IS NOT NULL").fetchone()[0]
    if "xml_name" in cols:
        info["rows_with_xml_name"] = con.execute(
            f"SELECT COUNT(*) FROM {rel} WHERE NULLIF(xml_name, '') IS NOT NULL").fetchone()[0]
    if "match_type" in cols:
        info["match_types"] = dict(con.execute(
            f"SELECT COALESCE(match_type, ''), COUNT(*) FROM {rel} GROUP BY 1 ORDER BY 2 DESC").fetchall())
    if "tax_year" in cols:
        info["tax_years"] = dict(con.execute(
            f"SELECT tax_year, COUNT(*) FROM {rel} GROUP BY 1 ORDER BY 1").fetchall())
    return info


def write_readme(path: Path, manifest: Dict) -> None:
    r = manifest["release"]
    a = manifest["as_of"]
    lines = [
        f"# {r['version']}",
        "",
        f"IRS Form 990 data for tax years {r['tax_years'][0]}-{r['tax_years'][1]}, built {r['created_at']}"
        f" from commit `{(r.get('git_commit') or 'unknown')[:12]}`{' (uncommitted changes)' if r.get('git_dirty') else ''}.",
        "",
        "## As of",
        "",
        "| Input | Data as of | Detail |",
        "|---|---|---|",
    ]
    xml = a["irs_990_xml"]
    lines.append(f"| IRS 990 e-file XML | {xml['as_of'] or 'unknown'} | "
                 + "; ".join(f"{z['filename']}: {z['parsed']:,} filings" for z in xml["zips"]) + " |")
    bmf = a["irs_bmf"]
    lines.append(f"| IRS EO Business Master File | {bmf['as_of'] or 'not loaded'} | {bmf['rows']:,} rows |")
    if "geocoding" in a:
        lines.append("| Geocoding | - | " + ", ".join(f"{k}: {v:,}" for k, v in a["geocoding"]["by_status"].items()) + " |")
    lines += [
        "",
        "IRS 990 dates are the newest file timestamp inside each IRS ZIP, which is when the IRS built it.",
        "",
        "## Files",
        "",
        "| File | Rows | With object id | sha256 |",
        "|---|---|---|---|",
    ]
    for f in manifest["files"]:
        cited = f.get("rows_with_object_id")
        lines.append(f"| `{f['name']}` | {f['rows']:,} | {'' if cited is None else f'{cited:,}'} | `{f['sha256'][:16]}…` |")
    lines += [
        "",
        "## Citing a row",
        "",
        "Every row ends with `object_id`, `xml_name`, `source_zip` and `match_type`.",
        "",
        "- `object_id` is the IRS e-file object id. The filing is `<object_id>_public.xml` inside `source_zip`,",
        "  from the IRS Form 990 series downloads page. It is blank only when the file was not named that way.",
        "- `match_type` is `reported` for every row read straight off a filing. For grants it says where",
        "  `recipient_ein_resolved` came from: `reported` (printed on the filing); `link:<rule>` or a matching",
        "  step (`authoritative`, `authoritative_name_only`, `geo_name`, `bmf`, `phonebook`, `name_address`,",
        "  `address`, `name`, `gin`, `llm`), which are inferences; or, with no EIN, `foreign`, `synthetic`,",
        "  `unmatched` or `geo_fallback` (`grant_ein` is only the largest filer nearby).",
        "  `unknown_legacy` rows were loaded before the filed EIN was kept. `recipient_ein_filed` is always as",
        "  filed; `grant_ein` is the pipeline's working key and can hold country codes or synthetic ids.",
        "- `*_pct` and `*_ptile` columns are computed from the filing, not reported on it.",
        "",
        f"Cite as: DataRepublican 990 data, release {r['version']}, file, object_id.",
        "",
    ]
    if manifest.get("warnings"):
        lines += ["## Warnings", ""] + [f"- {w}" for w in manifest["warnings"]] + [""]
    path.write_text("\n".join(lines), encoding="utf-8")


def build_release(args) -> Path:
    final_dir = Path(args.final_dir)
    db_path = Path(args.db_path)
    zips_dir = Path(args.zips_dir)
    if not db_path.exists():
        raise SystemExit(f"No database at {db_path}")
    warnings = check_exports(final_dir, db_path, args.force)

    now = dt.datetime.now(UTC)
    years = f"{args.years[0]}" if args.years[0] == args.years[1] else f"{args.years[0]}-{args.years[1]}"
    version = args.version or f"irs990-ty{years}-{now:%Y%m%d}"
    out = Path(args.out_dir) / version
    if out.exists():
        if not args.overwrite:
            raise SystemExit(f"{out} already exists (--version to name another, --overwrite to replace)")
        shutil.rmtree(out)
    out.mkdir(parents=True)

    con = open_db(db_path)
    try:
        as_of = collect_as_of(con, zips_dir, args.years[0], args.years[1])
        if not as_of["irs_990_xml"]["zips"]:
            warnings.append(f"No IRS ZIPs for tax years {years} in the database")
        if not as_of["irs_bmf"]["rows"]:
            warnings.append("The IRS BMF was not loaded, so no grant recipient was matched against it")
    finally:
        con.close()

    files = []
    mem = duckdb.connect()
    for name in RELEASE_FILES:
        tsv = final_dir / name
        if not tsv.exists():
            continue
        info = describe_file(mem, tsv)
        gz = out / f"{tsv.name}.gz"
        with open(tsv, "rb") as src, gzip.GzipFile(gz, "wb", mtime=0) as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        files.append({"name": gz.name, "bytes": gz.stat().st_size, "sha256": _sha256(gz),
                      "uncompressed_sha256": _sha256(tsv), **info})
    mem.close()

    commit = _git("rev-parse", "HEAD")
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "release": {
            "version": version,
            "created_at": _iso(now),
            "tax_years": list(args.years),
            "git_commit": commit,
            "git_dirty": bool(_git("status", "--porcelain", "--", ".")) if commit else None,
            "python": platform.python_version(),
            "duckdb": duckdb.__version__,
        },
        "as_of": as_of,
        "files": files,
        "citation_columns": list(CITATION_COLUMNS),
        "warnings": warnings,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")
    write_readme(out / "README.md", manifest)
    print(f"Release {version}: {out}")
    for w in warnings:
        print(f"  warning: {w}")
    return out


def publish(out: Path, repo: str) -> None:
    version = out.name
    assets = [str(p) for p in sorted(out.iterdir())]
    cmd = ["gh", "release", "create", version, *assets, "--repo", repo,
           "--title", version, "--notes-file", str(out / "README.md")]
    print("Publishing:", " ".join(cmd[:4]), "...", "--repo", repo)
    subprocess.run(cmd, check=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--years", nargs=2, type=int, metavar=("START", "END"), required=True)
    ap.add_argument("--final-dir", default=paths.FINAL_DIR)
    ap.add_argument("--db-path", default=paths.DB_PATH)
    ap.add_argument("--zips-dir", default=paths.ZIPS_DIR)
    ap.add_argument("--out-dir", default=os.path.join(paths.DATA_DIR, "releases"))
    ap.add_argument("--version", help="release name (default irs990-ty<years>-<yyyymmdd>)")
    ap.add_argument("--overwrite", action="store_true", help="replace a release folder of the same name")
    ap.add_argument("--force", action="store_true", help="release even if the exports look stale")
    ap.add_argument("--publish", metavar="OWNER/REPO", help="also create a GitHub release there with gh")
    args = ap.parse_args(argv)
    out = build_release(args)
    if args.publish:
        publish(out, args.publish)
    return 0


if __name__ == "__main__":
    sys.exit(main())
