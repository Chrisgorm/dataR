#!/usr/bin/env python3
"""
models/irsbmf.py - one row of the IRS Exempt Organizations Business Master File (eo1-eo4.csv)

Fields match the IrsBmf table in schema_duckdb.sql. bmf_processor.py builds these
from the staging BMF table, and address_matcher.py / einless_processor.py join the
owned Address rows on owner_id = irsbmf_id AND address_type = 'bmf'.
"""

from dataclasses import dataclass, field
from typing import Optional
from .base import BaseModel
from .address import Address


@dataclass
class IrsBmf(BaseModel):
    irsbmf_id: Optional[str] = field(default=None, init=False)
    ein: str = ""
    name: Optional[str] = None
    ico: Optional[str] = None
    group_code: Optional[str] = None
    subsection: Optional[str] = None
    affiliation: Optional[int] = None
    classification: Optional[str] = None
    ruling: Optional[str] = None
    deductibility: Optional[int] = None
    foundation: Optional[str] = None
    activity: Optional[str] = None
    organization: Optional[int] = None
    status: Optional[str] = None
    tax_period: Optional[int] = None
    asset_cd: Optional[int] = None
    income_cd: Optional[int] = None
    filing_req_cd: Optional[str] = None
    pf_filing_req_cd: Optional[int] = None
    acct_pd: Optional[str] = None
    asset_amt: Optional[float] = None
    income_amt: Optional[float] = None
    revenue_amt: Optional[float] = None
    ntee_cd: Optional[str] = None
    sort_name: Optional[str] = None
    source_file: Optional[str] = None
    created_at: Optional[str] = None

    @property
    def id(self) -> str:
        if self.irsbmf_id is None:
            self.irsbmf_id = self.generate_id()
        return self.irsbmf_id

    def build_address(self, street: Optional[str] = None, city: Optional[str] = None,
                      state: Optional[str] = None, zip_code: Optional[str] = None) -> Address:
        """The organization's address as the BMF lists it. Address.prep_for_insert splits ZIP+4."""
        address = Address(
            ein=self.ein or "",
            name=self.name or "",
            address_line1=street or "",
            city=city or "",
            state=state or "",
            zip_code=zip_code or "",
            address_type="bmf",
            owner_id=self.id,
        )
        address.prep_for_insert()
        return address
