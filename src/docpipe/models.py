"""Data contracts shared by every stage. All money is Decimal, never float."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class Status(str, Enum):
    AUTO_APPROVED = "auto_approved"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


class Severity(str, Enum):
    WARNING = "warning"   # -> needs_review
    ERROR = "error"       # -> rejected


class Reason(str, Enum):
    MATH_LINE = "MATH_LINE"
    MATH_NET_TOTAL = "MATH_NET_TOTAL"
    MATH_TAX = "MATH_TAX"
    MATH_GROSS = "MATH_GROSS"
    MATH_PAYABLE = "MATH_PAYABLE"
    UNKNOWN_VAT_RATE = "UNKNOWN_VAT_RATE"
    INVALID_IBAN = "INVALID_IBAN"
    INVALID_VAT_ID = "INVALID_VAT_ID"
    INVALID_TAX_NUMBER = "INVALID_TAX_NUMBER"
    MISSING_SUPPLIER_TAX_ID = "MISSING_SUPPLIER_TAX_ID"
    KLEINUNTERNEHMER_VAT = "KLEINUNTERNEHMER_VAT"
    ZERO_VAT_NO_REASON = "ZERO_VAT_NO_REASON"
    MISSING_FIELD = "MISSING_FIELD"
    DUPLICATE_FILE = "DUPLICATE_FILE"
    DUPLICATE_INVOICE = "DUPLICATE_INVOICE"
    QTY_OVERBILLED = "QTY_OVERBILLED"
    QTY_UNDERBILLED = "QTY_UNDERBILLED"
    NO_DELIVERY_NOTE = "NO_DELIVERY_NOTE"
    SKU_NOT_DELIVERED = "SKU_NOT_DELIVERED"
    PDF_XML_MISMATCH = "PDF_XML_MISMATCH"
    CREDIT_NOTE = "CREDIT_NOTE"
    NON_EUR_CURRENCY = "NON_EUR_CURRENCY"
    DATE_INCONSISTENT = "DATE_INCONSISTENT"
    VAT_ID_UNVERIFIABLE = "VAT_ID_UNVERIFIABLE"
    DELIVERY_NOTE_SHARED = "DELIVERY_NOTE_SHARED"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    PARSE_ERROR = "PARSE_ERROR"
    NO_TEXT_LAYER = "NO_TEXT_LAYER"
    UNSUPPORTED_FILE = "UNSUPPORTED_FILE"
    NOT_AN_INVOICE = "NOT_AN_INVOICE"
    ZERO_TOTAL = "ZERO_TOTAL"
    TEXT_READING_UNVERIFIED = "TEXT_READING_UNVERIFIED"


class Issue(BaseModel):
    code: Reason
    severity: Severity
    message: str
    field: Optional[str] = None


class LineItem(BaseModel):
    position: int = 0
    sku: Optional[str] = None            # Artikelnummer, the matching key
    description: str = ""
    quantity: Decimal
    unit: Optional[str] = None
    unit_price: Decimal                  # net, per price unit
    price_base_quantity: Decimal = Decimal("1")   # "price per 100 pcs" -> 100 (EN16931 BT-149)
    line_adjustment: Decimal = Decimal("0")       # line-level charges (+) minus allowances (-)
    net_amount: Decimal                  # as stated on the document
    vat_rate: Decimal = Decimal("19")    # percent
    po_number: Optional[str] = None      # Bestellnummer, if given per line
    line_id: Optional[str] = None        # as printed ("0101"); position is the running index
    parent_line_id: Optional[str] = None # EXTENDED sub-invoice lines: child of a GROUP line
    line_status: Optional[str] = None    # DETAIL | GROUP | INFORMATION (EXTENDED)


class Allowance(BaseModel):
    """Document-level discount (negative effect) or charge such as freight."""
    amount: Decimal                      # always positive
    is_charge: bool = False              # True = Versandkosten etc., False = Rabatt/Skonto
    vat_rate: Decimal = Decimal("19")
    reason: str = ""


class VatBreakdown(BaseModel):
    rate: Decimal
    basis: Decimal
    tax: Decimal
    category: Optional[str] = None       # S, Z, E, AE (reverse charge), K (intra-EU), G (export), O
    exemption_reason: Optional[str] = None


class Invoice(BaseModel):
    invoice_number: Optional[str] = None
    issue_date: Optional[dt.date] = None
    due_date: Optional[dt.date] = None
    currency: str = "EUR"
    type_code: Optional[str] = None              # 380 invoice, 381 credit note, ...
    is_credit_note: bool = False
    supplier_name: Optional[str] = None
    supplier_iban: Optional[str] = None
    supplier_vat_id: Optional[str] = None        # USt-IdNr
    supplier_tax_number: Optional[str] = None    # Steuernummer
    buyer_name: Optional[str] = None
    buyer_reference: Optional[str] = None        # Leitweg-ID (XRechnung routing id)
    po_number: Optional[str] = None              # Bestellnummer
    delivery_note_refs: list[str] = Field(default_factory=list)
    is_kleinunternehmer: bool = False            # §19 UStG
    line_items: list[LineItem] = Field(default_factory=list)
    allowances: list[Allowance] = Field(default_factory=list)
    vat_breakdown: list[VatBreakdown] = Field(default_factory=list)
    total_net: Optional[Decimal] = None          # tax basis total
    total_tax: Optional[Decimal] = None
    total_gross: Optional[Decimal] = None
    prepaid: Optional[Decimal] = None            # None = not stated (e.g. MINIMUM profile), distinct from 0
    rounding_amount: Decimal = Decimal("0")      # EN16931 BT-114
    amount_due: Optional[Decimal] = None


class DeliveryLine(BaseModel):
    sku: str
    description: str = ""
    quantity_delivered: Decimal


class DeliveryNote(BaseModel):
    note_number: Optional[str] = None
    date: Optional[dt.date] = None
    supplier_name: Optional[str] = None
    po_number: Optional[str] = None
    invoice_ref: Optional[str] = None
    lines: list[DeliveryLine] = Field(default_factory=list)


class Extraction(BaseModel):
    """Output of the extract stage."""
    invoice: Optional[Invoice] = None
    delivery_note: Optional[DeliveryNote] = None
    method: str = "none"          # cii_xml | ubl_xml | pdf_text | llm | json
    unsupported_reason: Optional[str] = None   # e.g. ZUGFeRD 1.x XML, FatturaPA
    not_an_invoice: bool = False               # text layer has no invoice vocabulary at all
    confidence: float = 1.0       # 1.0 for structured XML, lower for text/LLM paths
    notes: list[str] = Field(default_factory=list)


class Decision(BaseModel):
    source: str
    sha256: str
    doc_type: str
    status: Status
    issues: list[Issue] = Field(default_factory=list)
    extraction: Optional[Extraction] = None
    approval: str = "auto"        # "auto" | "manual" (human approved it in the review queue)
