#!/usr/bin/env python3
"""
parse_schedule_c.py - Parse Schedule C (Political Campaign and Lobbying Activities) from IRS 990 forms

Every recipient row in the filing becomes a PoliticalContribution, whatever its
amount and whether or not it names an EIN. An amount that is not a plain number
is stored as NULL with a row in AmountReviews.
"""

from lxml import etree  # type: ignore
import logging
from xpaths import NAMESPACES, SCHEDULE_C_XPATHS, SCHEDULE_C_AMOUNT_XPATHS, SCHEDULE_C_RECIPIENT_XPATHS, SCHEDULE_C_EIN_XPATHS
from xpath_utils import find_element
from money import read_element
from parse_utils import record_amount
from typing import List, Dict, Any
from models.political_contribution import PoliticalContribution

_X = lambda path: etree.XPath(path, namespaces=NAMESPACES)
_527_NAME1 = [_X("irs:OrganizationBusinessName/irs:BusinessNameLine1Txt")]
_527_NAME2 = [_X("irs:OrganizationBusinessName/irs:BusinessNameLine2Txt")]
_527_EIN = [_X("irs:EIN")]
_527_AMOUNT = [_X("irs:PaidInternalFundsAmt")]
_527_ADDRESS = [_X("irs:USAddress")]
_NONCHAR_NAME = [_X("irs:BusinessNameLine1Txt")]
_NONCHAR_AMOUNT = [_X("irs:AmountTxt")]
_NONCHAR_ADDRESS = [_X("irs:USAddressGrp")]
_ADDR = {k: [_X(f"irs:{tag}")] for k, tag in [
    ("address_line1", "AddressLine1Txt"), ("address_line2", "AddressLine2Txt"),
    ("city", "CityNm"), ("state", "StateAbbreviationCd"), ("zip_code", "ZIPCd")]}


def _text(elem):
    # find_element returns the element itself; a leaf element is falsy, so test against None.
    if elem is None or elem.text is None:
        return None
    return elem.text.strip() or None


def _first(elem, xpaths):
    return find_element(elem, xpaths, NAMESPACES)


def parse_contributions(root, xml_filename: str, filer_ein: str, filer_name: str, tax_year: int, form_type: str, context=None) -> List[Dict[str, Any]]:
    contributions = []
    charity = context.getCharity() if context is not None else None
    for xpath in SCHEDULE_C_XPATHS.get(form_type, []):
        for elem in xpath(root):
            if elem.tag.endswith('Section527PoliticalOrgGrp'):
                name = " ".join(t for t in (_text(_first(elem, _527_NAME1)), _text(_first(elem, _527_NAME2))) if t)
                recipient_ein = _text(_first(elem, _527_EIN))
                amount_elem = _first(elem, _527_AMOUNT)
                address_elem = _first(elem, _527_ADDRESS)
            elif elem.tag.endswith('NoncharitableExemptOrgSchGrp'):
                name = _text(_first(elem, _NONCHAR_NAME)) or ""
                recipient_ein = None
                amount_elem = _first(elem, _NONCHAR_AMOUNT)
                address_elem = _first(elem, _NONCHAR_ADDRESS)
            else:
                name = _text(_first(elem, SCHEDULE_C_RECIPIENT_XPATHS)) or ""
                recipient_ein = _text(_first(elem, SCHEDULE_C_EIN_XPATHS))
                amount_elem = _first(elem, SCHEDULE_C_AMOUNT_XPATHS)
                address_elem = None

            reading = read_element(amount_elem)
            contributions.append({
                'filer_ein': filer_ein,
                'filer_name': filer_name,
                'recipient': name,
                'recipient_ein': recipient_ein,
                'amount': reading.value,
                'tax_year': tax_year,
            })
            if context is None:
                continue

            contribution = PoliticalContribution(
                filer_ein=filer_ein,
                charity_id=charity.id if charity else None,
                recipient=name,
                recipient_ein=recipient_ein,
                amount=reading.value,
                tax_year=tax_year,
            )
            context.addObjectToDatabase(contribution)
            contribution.set_id_if_needed()
            record_amount(context, reading, 'political_contribution', 'amount', contribution.political_id, charity)

            if address_elem is not None:
                parts = {k: _text(_first(address_elem, xp)) for k, xp in _ADDR.items()}
                if any(parts.values()):
                    try:
                        context.addObjectToDatabase(contribution.build_address(**parts))
                    except Exception as e:
                        logging.error(f"Schedule C address for {name!r} in {xml_filename}: {e}")
    return contributions
