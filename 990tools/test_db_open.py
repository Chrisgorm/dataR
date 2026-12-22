import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import duckdb
import pytest

from db_open import DatabaseBusyError, open_db

HERE = Path(__file__).resolve().parent


@pytest.fixture
def db_file(tmp_path):
    path = tmp_path / "t.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE t AS SELECT 1 AS a")
    con.close()
    return path


def test_opens_read_only_unless_asked_to_write(db_file):
    con = open_db(db_file)
    assert con.execute("SELECT a FROM t").fetchone() == (1,)
    with pytest.raises(duckdb.Error):
        con.execute("INSERT INTO t VALUES (2)")
    con.close()
    con = open_db(db_file, write=True)
    con.execute("INSERT INTO t VALUES (2)")
    con.close()


def test_a_missing_file_is_not_created_by_a_reader(tmp_path):
    with pytest.raises(FileNotFoundError, match="No database at"):
        open_db(tmp_path / "nope.duckdb")
    assert not (tmp_path / "nope.duckdb").exists()


def test_settings_are_shared_and_can_be_overridden(db_file, monkeypatch):
    monkeypatch.setenv("DUCKDB_MEMORY_LIMIT", "1GB")
    con = open_db(db_file)
    assert con.execute("SELECT current_setting('threads')").fetchone()[0] == 4
    limit = con.execute("SELECT current_setting('memory_limit')").fetchone()[0]
    assert limit.replace(" ", "") in ("1GB", "953.6MiB")
    con.close()
    con = open_db(db_file, settings={"threads": 2})
    assert con.execute("SELECT current_setting('threads')").fetchone()[0] == 2
    con.close()


def test_a_database_held_by_another_process_says_so(db_file):
    holder = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(f"""
            import duckdb, sys
            con = duckdb.connect({str(db_file)!r})
            print("ready", flush=True)
            sys.stdin.read()
        """)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        with pytest.raises(DatabaseBusyError) as err:
            open_db(db_file)
        assert isinstance(err.value, duckdb.IOException)
        assert f"process {holder.pid}" in str(err.value)
        assert "Try again when it finishes" in str(err.value)
    finally:
        holder.stdin.close()
        holder.wait(timeout=30)


def test_no_tool_opens_a_database_file_on_its_own():
    allowed = {"db_open.py", "loggingDuckDB.py", "database_operations.py"}
    offenders = []
    for path in HERE.rglob("*.py"):
        rel = path.relative_to(HERE)
        if rel.parts[0] == "archive" or rel.name.startswith("test_") or rel.name in allowed:
            continue
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if re.search(r"duckdb\.connect\((?!\))", line):
                offenders.append(f"{rel}:{n}")
    assert not offenders, "use db_open.open_db: " + ", ".join(offenders)
