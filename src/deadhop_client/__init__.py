"""Python client for deadhop: create bitcoin invoices over ContextVM (Nostr) and follow them until paid."""

from ._client import CALL_TIMEOUT, CONNECT_TIMEOUT, Deadhop, __version__
from ._config import ServiceConfig, normalize_pubkey, parse_config
from ._errors import ERROR_CODES, ApiError, ErrorCode
from ._models import Invoice, InvoiceStatus, Network, ServiceInfo, parse_info, parse_invoice, uri_matches
from ._pow import MAX_POW_BITS, leading_zero_bits

__all__ = [
    "CALL_TIMEOUT",
    "CONNECT_TIMEOUT",
    "ERROR_CODES",
    "MAX_POW_BITS",
    "ApiError",
    "Deadhop",
    "ErrorCode",
    "Invoice",
    "InvoiceStatus",
    "Network",
    "ServiceConfig",
    "ServiceInfo",
    "__version__",
    "leading_zero_bits",
    "normalize_pubkey",
    "parse_config",
    "parse_info",
    "parse_invoice",
    "uri_matches",
]
