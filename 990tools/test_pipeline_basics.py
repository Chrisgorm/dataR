import functools
import http.server
import io
import os
import sys
import threading
import zipfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from download_utils import download_zip, is_complete_zip


def _zip_bytes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.xml", "<Return/>" * 2000)
    return buf.getvalue()


@pytest.fixture
def server(tmp_path, monkeypatch):
    root = tmp_path / "www"
    root.mkdir()
    data = _zip_bytes()
    (root / "good.zip").write_bytes(data)
    (root / "cut.zip").write_bytes(data[: len(data) // 2])
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def test_download_zip_keeps_a_complete_file(server, tmp_path):
    dest = tmp_path / "out" / "good.zip"
    dest.parent.mkdir()
    assert download_zip(f"{server}/good.zip", dest)
    assert is_complete_zip(dest)
    assert not dest.with_name("good.zip.part").exists()


def test_download_zip_rejects_a_cut_off_file(server, tmp_path):
    dest = tmp_path / "cut.zip"
    assert not download_zip(f"{server}/cut.zip", dest)
    assert not dest.exists()
    assert not dest.with_name("cut.zip.part").exists()


def test_a_partial_file_from_an_earlier_run_is_fetched_again(server, tmp_path):
    dest = tmp_path / "good.zip"
    dest.write_bytes(_zip_bytes()[:100])
    assert download_zip(f"{server}/good.zip", dest)
    assert is_complete_zip(dest)


def test_missing_url_fails_without_leaving_a_file(server, tmp_path):
    dest = tmp_path / "nope.zip"
    assert not download_zip(f"{server}/nope.zip", dest)
    assert not dest.exists()


def test_irsbmf_model_matches_schema_and_owns_its_address():
    import duckdb
    from models import IrsBmf
    here = os.path.dirname(os.path.abspath(__file__))
    ddl = open(os.path.join(here, "schema_duckdb.sql")).read()
    start = ddl.index("CREATE TABLE IF NOT EXISTS IrsBmf")
    conn = duckdb.connect()
    conn.execute(ddl[start:ddl.index(");", start) + 2])
    columns = [r[0] for r in conn.execute("DESCRIBE IrsBmf").fetchall()]
    assert columns == IrsBmf.get_db_field_names()

    bmf = IrsBmf(ein="123456789", name="EXAMPLE FUND")
    address = bmf.build_address(street="1 MAIN ST", city="SPRINGFIELD", state="IL", zip_code="62701-1234")
    assert (address.address_type, address.owner_id) == ("bmf", bmf.irsbmf_id)
    assert (address.zip_code, address.zip4) == ("62701", "1234")


def test_schema_has_no_machine_specific_paths():
    here = os.path.dirname(os.path.abspath(__file__))
    assert "/Volumes/" not in open(os.path.join(here, "schema_duckdb.sql")).read()
    assert os.path.exists(os.path.join(here, "US_zips.txt.gz"))


def _parse(name):
    from lxml import etree
    from base_parser import BaseParser
    from models import Charity
    from pending_database_context import PendingDatabaseContext
    from xml_processor import XMLProcessor
    root = etree.parse(os.path.join(HERE, "test_xmls", name), etree.XMLParser(recover=True)).getroot()
    form_type, tax_year, ein = XMLProcessor._extract_form_header_batch(XMLProcessor.__new__(XMLProcessor), root)
    ctx = PendingDatabaseContext()
    charity = Charity(ein=ein, tax_year=tax_year, form_type=form_type, xml_name=name)
    charity.prep_for_insert()
    ctx.addObjectToDatabase(charity)
    BaseParser.create_parser(form_type).parse_form(root, name, {}, ctx, cached_charity=charity)
    return charity, ctx


def test_form_990_grant_total_is_part_ix_lines_1_to_3():
    charity, _ = _parse("SierraClub.xml")
    assert charity.grants_to_others == 1038618


def test_990pf_keyword_expense_lines_go_to_review_once_each():
    # Sloan lists "CONFERENCES AND EVENTS" 141,938 and "BOARD OF TRUSTEES(... MEETINGS)" 146,723.
    charity, ctx = _parse("Sloan.xml")
    rows = [r for r in ctx.getObjectsByType("amountreview") if r.status == "KEYWORD_MATCH"]
    assert sorted(r.parsed_value for r in rows) == [141938, 146723]
    assert all(r.field_name == "conferences" for r in rows)
    assert charity.conferences_amt == 0


def test_every_parsed_row_has_a_source_key():
    _, ctx = _parse("CHAI.xml")
    for kind in ("grant", "officer", "contractor"):
        keys = [o.source_key for o in ctx.getObjectsByType(kind)]
        assert keys and all(keys) and len(set(keys)) == len(keys)
