#!/usr/bin/env python3
"""Check a release built from the sample filings: every row cites its filing.

    python ci/check_release.py <release dir>
"""

import csv
import gzip
import hashlib
import json
import sys
from pathlib import Path

GRANT_MATCH_TYPES = {"reported", "authoritative", "authoritative_name_only", "geo_name", "geo_fallback", "bmf",
                     "phonebook", "name_address", "address", "name", "gin", "llm",
                     "foreign", "synthetic", "unmatched"}
# Floors, not exact counts, so a parser fix that finds more rows does not fail CI.
MIN_ROWS = {"charities": 15, "grants": 1000, "contractors": 40, "officers": 100}

errors = []


def fail(msg):
    errors.append(msg)
    print(f"::error::{msg}")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(release):
    manifest = json.loads((release / "manifest.json").read_text())
    if not (release / "README.md").exists():
        fail("README.md missing")

    xml = manifest["as_of"]["irs_990_xml"]
    if not xml["as_of"]:
        fail("manifest has no as-of date for the IRS 990 XML")
    for z in xml["zips"]:
        if not z.get("sha256") or not z.get("newest_entry"):
            fail(f"{z['filename']}: missing sha256 or newest_entry")

    for f in manifest["files"]:
        path = release / f["name"]
        kind = f["name"].replace("_latest.tsv.gz", "")
        if sha256(path) != f["sha256"]:
            fail(f"{f['name']}: sha256 does not match the manifest")
        with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
        if len(rows) != f["rows"]:
            fail(f"{f['name']}: {len(rows)} rows, manifest says {f['rows']}")
        if len(rows) < MIN_ROWS.get(kind, 0):
            fail(f"{f['name']}: only {len(rows)} rows, expected at least {MIN_ROWS[kind]}")
        for col in manifest["citation_columns"]:
            if rows and col not in rows[0]:
                fail(f"{f['name']}: no {col} column")
        bad = 0
        for r in rows:
            if not r["xml_name"] or not r["source_zip"] or not r["match_type"]:
                bad += 1
                continue
            irs_named = r["xml_name"].endswith("_public.xml")
            if irs_named != bool(r["object_id"]):
                bad += 1
            elif r["object_id"] and r["xml_name"] != f"{r['object_id']}_public.xml":
                bad += 1
            elif kind == "grants" and r["match_type"] not in GRANT_MATCH_TYPES \
                    and not r["match_type"].startswith("link:"):
                bad += 1
            elif kind != "grants" and r["match_type"] != "reported":
                bad += 1
        if bad:
            fail(f"{f['name']}: {bad} of {len(rows)} rows without a usable citation")
        print(f"{f['name']}: {len(rows):,} rows, match types {f.get('match_types')}")

    grants = [f for f in manifest["files"] if f["name"].startswith("grants_")]
    if not grants:
        fail("no grants file")
    elif grants[0]["match_types"].get("unknown_legacy"):
        fail("grants built by this pipeline should never be 'unknown_legacy'")

    if errors:
        print(f"{len(errors)} problem(s)")
        return 1
    print("Release OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
