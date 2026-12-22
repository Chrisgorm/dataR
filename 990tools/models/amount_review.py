"""
models/amount_review.py - the review group for amounts that were not a plain number.

One row per amount whose status is not OK. The row it belongs to keeps
whatever number could be read (or NULL); this row keeps the text as filed.
"""

from dataclasses import dataclass, field
from typing import Optional
from .base import BaseModel


@dataclass
class AmountReview(BaseModel):
    amount_review_id: Optional[str] = field(default=None, init=False)
    xml_name: str = ""
    filer_ein: str = ""
    tax_year: int = 0
    record_type: str = ""
    record_id: Optional[str] = None
    field_name: str = ""
    raw_text: Optional[str] = None
    parsed_value: Optional[float] = None
    status: str = ""
    created_at: Optional[str] = None
