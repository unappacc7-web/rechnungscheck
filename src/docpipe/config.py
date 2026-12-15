"""Central constants. Change here, not in the checks."""
from decimal import Decimal

CENT = Decimal("0.01")
ROUNDING_TOLERANCE = Decimal("0.02")   # per document-level comparison
LINE_TOLERANCE = Decimal("0.01")       # qty * unit price vs. line net

# Standard German VAT rates (percent). Others -> needs_review, not rejected.
KNOWN_VAT_RATES = {Decimal("19"), Decimal("7"), Decimal("0")}

# Below this extraction confidence (LLM / text-regex path) a document always
# goes to human review, even if all math checks pass.
MIN_CONFIDENCE = 0.85

OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "qwen3.5:9b"
OLLAMA_TIMEOUT_S = 120

DB_FILENAME = "reviews.db"

# Extraction methods whose output is exact enough to justify a hard REJECT.
TRUSTED_METHODS = {"cii_xml", "ubl_xml", "zugferd1_xml", "json"}

# An invoice dated up to this many days in the future is accepted (invoices are sometimes pre-dated).
FUTURE_DATE_GRACE_DAYS = 7

# Default local web server settings (strictly loopback for GDPR/local-only privacy).
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
