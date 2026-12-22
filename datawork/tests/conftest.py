from __future__ import annotations

import json
import random
import sqlite3
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

NAMES = ["Acme Foundation", "Bright Futures Inc", "Coastal Health Alliance", "Delta Education Fund",
         "Evergreen Trust", "Frontier Science Institute", "Greenway Partners LLC", "Harbor Food Bank"]
VARIANTS = {
    "Acme Foundation": ["ACME FOUNDATION", "Acme Foundation, Inc.", "Acme Foundaton"],
    "Bright Futures Inc": ["Bright Futures", "BRIGHT FUTURES INC.", "Bright Futures Incorporated"],
    "Harbor Food Bank": ["Harbour Food Bank", "Harbor Food Bank "],
}
STATES = ["CA", "TX", "NY", "FL", "WA"]


def grant_rows(n: int, seed: int = 7) -> list[dict]:
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        name = rnd.choice(NAMES)
        if name in VARIANTS and rnd.random() < 0.4:
            name = rnd.choice(VARIANTS[name])
        amt = rnd.choice([f"${rnd.randint(1, 900) * 1000:,}", str(rnd.randint(1, 900) * 1000), "N/A"])
        rows.append({
            "Grant ID": f"G{i:06d}",
            "Recipient Name": name,
            "State": rnd.choice(STATES),
            "Amount": amt,
            "Award Date": f"20{rnd.randint(19, 24)}-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}",
            "Zip": f"{rnd.randint(1000, 99999):05d}",
            "Program": rnd.choice(["Health", "Education", "Arts", "Environment"]),
            "Empty": "",
        })
    rows.append(dict(rows[0]))  # one exact duplicate
    return rows


def write_csv(path: Path, rows: list[dict]) -> Path:
    cols = list(rows[0])
    with open(path, "w") as fh:
        fh.write(",".join(cols) + "\n")
        for r in rows:
            fh.write(",".join(f'"{r[c]}"' if "," in str(r[c]) else str(r[c]) for c in cols) + "\n")
    return path


@pytest.fixture
def grants_csv(tmp_path) -> Path:
    return write_csv(tmp_path / "grants.csv", grant_rows(400))


@pytest.fixture
def grants_sqlite(tmp_path) -> Path:
    db = tmp_path / "grants.db"
    rows = grant_rows(300)
    with sqlite3.connect(db) as c:
        c.execute('CREATE TABLE grants ("Grant ID" TEXT, "Recipient Name" TEXT, State TEXT, Amount TEXT, '
                  '"Award Date" TEXT, Zip TEXT, Program TEXT, Empty TEXT)')
        c.executemany("INSERT INTO grants VALUES (?,?,?,?,?,?,?,?)", [tuple(r.values()) for r in rows])
        c.execute("CREATE TABLE other (x INT)")
    return db


@pytest.fixture
def api_server(tmp_path):
    """A paged JSON API: /items?page=N with a `next` URL, 3 pages of 50."""
    root = tmp_path / "api"
    root.mkdir()
    rows = grant_rows(150)

    class H(SimpleHTTPRequestHandler):
        calls = 0

        def do_GET(self):  # noqa: N802
            H.calls += 1
            from urllib.parse import parse_qs, urlparse
            u = urlparse(self.path)
            page = int(parse_qs(u.query).get("page", ["1"])[0])
            chunk = rows[(page - 1) * 50: page * 50]
            body = {"meta": {"total": len(rows)},
                    "data": {"items": [{"id": r["Grant ID"], "recipient": {"name": r["Recipient Name"],
                                                                           "state": r["State"]},
                                        "amount": r["Amount"], "tags": ["a", "b"]} for r in chunk]},
                    "next": f"http://127.0.0.1:{self.server.server_port}/items?page={page + 1}"
                    if page * 50 < len(rows) else None}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(H, directory=str(root)))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}/items", H
    srv.shutdown()


@pytest.fixture
def notebook(tmp_path, grants_csv) -> Path:
    nb = {"cells": [
        {"cell_type": "markdown", "source": ["# explore"]},
        {"cell_type": "code", "source": ["%matplotlib inline\n", "import pandas as pd\n",
                                         f"df = pd.read_csv({str(grants_csv)!r})\n", "small = df.head(3)\n"]},
        {"cell_type": "code", "source": "print(len(df))"},
    ], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    p = tmp_path / "explore.ipynb"
    p.write_text(json.dumps(nb))
    return p
