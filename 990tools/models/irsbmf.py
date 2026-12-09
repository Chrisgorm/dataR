#!/usr/bin/env python3
"""models/irsbmf.py - IRS Business Master File (EO BMF) record.

Reconstructed: the original file was never committed. Fields mirror the IrsBmf
table in schema_duckdb.sql; the constructor and build_address() signatures are
the ones bmf_processor.py calls. Addresses are typed 'bmf', which is what
address_matcher.py and einless_processor.py filter on.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional, Union

from .address import Address
from .base import BaseModel

Number = Union[int, float, Decimal, str, None]


@dataclass
class IrsBmf(BaseModel):
    # First *_id field: BaseModel.set_id_if_needed() fills it with a UUID7.
    irsbmf_id: Optional[str] = None
    ein: str = ""
    name: Optional[str] = None
    ico: Optional[str] = None
    group_code: Optional[str] = None
    subsection: Optional[str] = None
    affiliation: Number = None
    classification: Optional[str] = None
    ruling: Optional[str] = None
    deductibility: Number = None
    foundation: Optional[str] = None
    activity: Optional[str] = None
    organization: Number = None
    status: Optional[str] = None
    tax_period: Number = None
    asset_cd: Number = None
    income_cd: Number = None
    filing_req_cd: Optional[str] = None
    pf_filing_req_cd: Number = None
    acct_pd: Optional[str] = None
    asset_amt: Number = None
    income_amt: Number = None
    revenue_amt: Number = None
    ntee_cd: Optional[str] = None
    sort_name: Optional[str] = None
    source_file: Optional[str] = None

    def build_address(
        self,
        street: Optional[str] = None,
        city: Optional[str] = None,
        state: Optional[str] = None,
        zip_code: Optional[str] = None,
    ) -> Address:
        """Build the Address owned by this BMF row (address_type 'bmf')."""
        self.set_id_if_needed()
        address = Address(
            ein=self.ein or "",
            name=self.name or "Unknown",
            address_line1=street or "",
            address_line2="",
            city=city or "",
            state=state or "",
            zip_code=zip_code or "",
            address_type="bmf",
            owner_id=self.irsbmf_id,
        )
        address.prep_for_insert()
        return address
