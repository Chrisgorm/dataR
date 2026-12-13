#!/usr/bin/env python3
"""
compare_amount_parsing.py - what the shared amount reader changes, before switching over.

Reads every *Amt element in a set of filings and compares the old readings with
money.read_amount. Writes one TSV row per amount whose value changes, and prints
a count per status.

    python compare_amount_parsing.py <dir-or-zip> [more ...] --out amount_changes.tsv
"""

import argparse
import csv
import os
import re
import sys
import zipfile
from collections import Counter
from lxml import etree

from money import read_amount

# Frozen copies of the pre-money.py behavior, kept only for this comparison.
_OLD_FLOAT = re.compile(r'-?\d*\.?\d+')


def old_parse_float_field(text):
    if not text:
        return 0.0
    cleaned = str(text).replace(',', '').replace('$', '').strip()
    m = _OLD_FLOAT.search(cleaned)
    if m:
        try:
            return float(m.group())
        except ValueError:
            pass
    return 0.0


def old_int_field(text):
    """parse_int_field and the inline int() conversions: anything but a bare integer was 0."""
    text = (text or "").strip()
    try:
        return int(text)
    except ValueError:
        return 0


def local_path(elem):
    parts = []
    while elem is not None:
        parts.append(etree.QName(elem).localname)
        elem = elem.getparent()
    return "/".join(reversed(parts))


def iter_filings(paths):
    for path in paths:
        if os.path.isdir(path):
            for dirpath, _, files in os.walk(path):
                for f in sorted(files):
                    full = os.path.join(dirpath, f)
                    if f.lower().endswith('.xml'):
                        with open(full, 'rb') as fh:
                            yield full, fh.read()
                    elif f.lower().endswith('.zip'):
                        yield from iter_zip(full)
        elif path.lower().endswith('.zip'):
            yield from iter_zip(path)
        else:
            with open(path, 'rb') as fh:
                yield path, fh.read()


def iter_zip(path):
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if name.lower().endswith('.xml'):
                yield f"{path}:{name}", z.read(name)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('paths', nargs='+')
    ap.add_argument('--out', default='amount_changes.tsv')
    args = ap.parse_args(argv)

    statuses = Counter()
    changed = Counter()
    files = amounts = 0
    parser = etree.XMLParser(recover=True, huge_tree=True)
    with open(args.out, 'w', newline='') as fh:
        w = csv.writer(fh, delimiter='\t')
        w.writerow(['filing', 'element', 'raw_text', 'old_float_parser', 'old_int_parser', 'new_value', 'status'])
        for name, data in iter_filings(args.paths):
            files += 1
            root = etree.fromstring(data, parser)
            if root is None:
                continue
            for elem in root.iter():
                if not isinstance(elem.tag, str) or not etree.QName(elem).localname.endswith('Amt'):
                    continue
                if len(elem):
                    continue
                amounts += 1
                reading = read_amount(elem.text)
                statuses[reading.status] += 1
                old_f = int(old_parse_float_field(elem.text))
                old_i = old_int_field(elem.text)
                new = reading.value
                if new != old_f or new != old_i:
                    changed[reading.status] += 1
                    w.writerow([name, local_path(elem), elem.text, old_f, old_i,
                                '' if new is None else new, reading.status])

    print(f"{files:,} filings, {amounts:,} amount fields")
    print(f"{'status':<16}{'fields':>12}{'value changes':>16}")
    for status, n in statuses.most_common():
        print(f"{status:<16}{n:>12,}{changed[status]:>16,}")
    print(f"changes written to {args.out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
