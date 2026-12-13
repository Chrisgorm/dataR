import os
import sys
import types

import duckdb
import pytest
from lxml import etree

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# models/__init__.py imports models.irsbmf, which is not committed. Stand in for it
# only when it is missing, so these tests run on a clean clone.
if not os.path.exists(os.path.join(HERE, "models", "irsbmf.py")):
    _stub = types.ModuleType("models.irsbmf")
    _stub.IrsBmf = type("IrsBmf", (), {})
    sys.modules["models.irsbmf"] = _stub

from money import (AmountReading, BLANK, FORMATTED, FROM_FREE_TEXT, MISSING, OK, PAREN_NEGATIVE,
                   RESTRICTED, UNREADABLE, find_amounts_in_text, read_amount)


@pytest.mark.parametrize("text, value, status", [
    ("1234", 1234.0, OK),
    ("-500", -500.0, OK),
    ("12.99", 12.99, OK),
    ("1234.00", 1234.0, OK),
    ("  77 ", 77.0, OK),
    ("", None, BLANK),
    ("   ", None, BLANK),
    ("RESTRICTED", None, RESTRICTED),
    ("$1,234.56", 1234.56, FORMATTED),
    ("1,234", 1234.0, FORMATTED),
    ("$ -500", -500.0, FORMATTED),
    ("-$500", -500.0, FORMATTED),
    ("(500)", -500.0, PAREN_NEGATIVE),
    ("($1,500)", -1500.0, PAREN_NEGATIVE),
    ("- 500", -500.0, FORMATTED),
    ("N/A", None, UNREADABLE),
    ("abc", None, UNREADABLE),
    ("1.2E5", None, UNREADABLE),
    ("1,234 - 2,000", None, UNREADABLE),
    ("12,34", None, UNREADABLE),
    ("--500", None, UNREADABLE),
])
def test_read_amount(text, value, status):
    reading = read_amount(text)
    assert reading == AmountReading(text, value, status)


def test_missing_is_not_blank():
    assert read_amount(None, present=False) == AmountReading(None, None, MISSING)
    assert not read_amount(None, present=False).needs_review
    assert read_amount("").needs_review


def test_free_text_amounts():
    found = find_amounts_in_text("Travel expenses $4,500 for 2019 board meeting, plus 1,200.50 lodging")
    assert [r.value for r in found] == [4500.0, 1200.5]
    assert all(r.status == FROM_FREE_TEXT for r in found)
    assert find_amounts_in_text("See Part IX line 17 for 2019") == []


# --- parser paths, against the committed sample filings ------------------------

def _parse(filename):
    from pending_database_context import PendingDatabaseContext
    from models import Charity
    from base_parser import BaseParser
    from xml_processor import XMLProcessor

    root = etree.parse(os.path.join(HERE, "test_xmls", filename), etree.XMLParser(recover=True)).getroot()
    form_type, tax_year, ein = XMLProcessor.__new__(XMLProcessor)._extract_form_header_batch(root)
    ctx = PendingDatabaseContext()
    charity = Charity(ein=ein, tax_year=tax_year, form_type=form_type, xml_name=filename)
    charity.prep_for_insert()
    ctx.addObjectToDatabase(charity)
    BaseParser.create_parser(form_type).parse_form(root, filename, {}, ctx, cached_charity=charity)
    return root, ctx, charity


def _count(root, *local_names):
    return sum(len(root.xpath(f".//*[local-name()='{n}']")) for n in local_names)


@pytest.mark.parametrize("filename", ["freedom_house.xml", "CHAI.xml", "SierraClub.xml"])
def test_every_990_grant_row_is_kept_once(filename):
    root, ctx, _ = _parse(filename)
    expected = _count(root, "RecipientTable", "GrantsToOrgOutsideUSGrp", "ForeignIndividualsGrantsGrp")
    assert len(ctx.objects["grant"]) == expected


def test_unpaid_officers_are_kept():
    root, ctx, _ = _parse("sample_990_3.xml")
    listed = [e for e in root.xpath(".//*[local-name()='Form990PartVIISectionAGrp']")
              if e.xpath("./*[local-name()='PersonNm']")]
    officers = ctx.objects["officer"]
    assert len(officers) >= len(listed)
    assert any(o.compensation == 0 for o in officers)


def test_political_contributions_are_saved_with_owner():
    _, ctx, charity = _parse("Alliance.xml")
    pcs = ctx.objects["political_contribution"]
    assert [(p.recipient, p.recipient_ein, p.amount) for p in pcs] == [
        ("ALLIANCE FOR GUN RESPONSIBILITY VICTORY FUND", "471304996", 6000.0)]
    assert pcs[0].charity_id == charity.id


def test_990ez_schedule_o_amounts_go_to_review_not_travel():
    _, ctx, charity = _parse("sample_990EZ_1.xml")
    assert charity.travel_amt is None
    reviews = ctx.objects["amountreview"]
    assert reviews and all(r.status == FROM_FREE_TEXT and r.field_name == "travel" for r in reviews)
    assert any(r.raw_text == "Bank fees $12" and r.parsed_value == 12.0 for r in reviews)


def test_restricted_amount_is_null_not_zero():
    from parse_utils import record_amount
    from pending_database_context import PendingDatabaseContext
    from models import Charity
    ctx = PendingDatabaseContext()
    ctx.addObjectToDatabase(Charity(ein="123456789", tax_year=2020, xml_name="x.xml"))
    assert record_amount(ctx, read_amount("RESTRICTED"), "charity", "receipt") is None
    [review] = ctx.objects["amountreview"]
    assert (review.raw_text, review.status, review.xml_name) == ("RESTRICTED", RESTRICTED, "x.xml")


def test_migration_makes_amounts_nullable_and_keeps_indexes():
    from migrate_nullable_amounts import ensure_amount_schema, migrate
    conn = duckdb.connect()
    conn.execute("CREATE TABLE Grants (grant_id INTEGER PRIMARY KEY, grant_amt DOUBLE NOT NULL, filer_ein VARCHAR)")
    conn.execute("CREATE INDEX idx_grants_filer ON Grants(filer_ein)")
    with pytest.raises(RuntimeError, match="migrate_nullable_amounts"):
        ensure_amount_schema(conn)
    migrate(conn)
    ensure_amount_schema(conn)
    conn.execute("INSERT INTO Grants VALUES (1, NULL, 'x')")
    assert conn.execute("SELECT index_name FROM duckdb_indexes() WHERE table_name = 'Grants'").fetchall() == [("idx_grants_filer",)]
