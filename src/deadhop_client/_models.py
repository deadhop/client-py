"""Strict validation of everything that crosses a trust boundary.

Every answer from the service is checked before any of it reaches the caller:
unexpected or missing fields, out-of-range numbers and a payment URI that does
not pay exactly the address and amount shown are all refused.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from ._errors import ApiError

InvoiceStatus = Literal["pending", "detected", "confirmed", "expired"]
"""Where an invoice is in its life."""

Network = Literal["bitcoin", "testnet", "testnet4", "signet", "regtest"]
"""Bitcoin network the service runs on."""

MAX_MONEY_SAT = 21_000_000 * 100_000_000
_STATUSES = ("pending", "detected", "confirmed", "expired")
_NETWORKS = ("bitcoin", "testnet", "testnet4", "signet", "regtest")
_INVOICE_ID = re.compile(r"[0-9a-f]{32}")
# Native segwit only; the charset also rules out anything that could break a URI.
_ADDRESS = re.compile(r"(bc1|tb1|bcrt1)[02-9ac-hj-np-z]{20,87}")


@dataclass(frozen=True, slots=True)
class Invoice:
    """An invoice as the service reports it."""

    id: str
    """32 lowercase hex characters. Anyone who has the id can look the invoice up."""
    address: str
    """Native segwit address that receives the payment (fresh per invoice)."""
    amount_sat: int
    memo: str
    """Written by whoever created the invoice, possibly a stranger: show it as plain text."""
    status: InvoiceStatus
    received_sat: int
    """Paid to the address so far, confirmed or not."""
    confirmed_sat: int
    """Paid with at least ``confirmations_required`` confirmations."""
    created_at: int
    expires_at: int
    settled_at: int | None
    bip21: str
    """``bitcoin:`` payment URI for exactly ``address`` and ``amount_sat``."""
    confirmations_required: int


@dataclass(frozen=True, slots=True)
class ServiceInfo:
    """What the service tells every caller about itself and its limits."""

    name: str
    version: str
    network: Network
    public_invoicing: bool
    """Whether callers that are not operators may create invoices (with proof of work)."""
    pow_bits: int
    """Proof of work asked of this caller for each new invoice (0 for operators)."""
    pow_window_secs: int
    min_confirmations: int
    default_expiry_secs: int
    max_expiry_secs: int
    min_amount_sat: int
    max_amount_sat: int
    is_admin: bool
    """Whether the signing key is one of the service's operators."""


class _Invalid(Exception):
    pass


def _int(v: Any, lo: int, hi: int | None = None) -> int:
    # JSON numbers: whole floats count as integers (as in JavaScript); booleans never do.
    if isinstance(v, bool):
        raise _Invalid
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if not isinstance(v, int) or v < lo or (hi is not None and v > hi):
        raise _Invalid
    return v


def _sats(v: Any) -> int:
    return _int(v, 0, MAX_MONEY_SAT)


def _text(v: Any, max_chars: int) -> str:
    # Counted in code points, as the service counts them.
    if not isinstance(v, str) or len(v) > max_chars:
        raise _Invalid
    return v


def _match(v: Any, pattern: re.Pattern[str]) -> str:
    if not isinstance(v, str) or not pattern.fullmatch(v):
        raise _Invalid
    return v


def _one_of(v: Any, allowed: tuple[str, ...]) -> Any:
    if v not in allowed:
        raise _Invalid
    return v


def _bool(v: Any) -> bool:
    if not isinstance(v, bool):
        raise _Invalid
    return v


def _exact(raw: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != set(fields):
        raise _Invalid
    return raw


def uri_matches(address: str, amount_sat: int, bip21: str) -> bool:
    """The payment URI must pay exactly the address and amount shown next to it."""
    whole, frac = divmod(amount_sat, 100_000_000)
    return bip21 == f"bitcoin:{address}?amount={whole}.{frac:08d}"


_INVOICE_FIELDS = tuple(Invoice.__dataclass_fields__)
_INFO_FIELDS = tuple(ServiceInfo.__dataclass_fields__)


def parse_invoice(raw: Any) -> Invoice:
    """Validate an invoice from the service. Raises ``ApiError('bad_response')``."""
    try:
        r = _exact(raw, _INVOICE_FIELDS)
        settled = r["settled_at"]
        inv = Invoice(
            id=_match(r["id"], _INVOICE_ID),
            address=_match(r["address"], _ADDRESS),
            amount_sat=_sats(r["amount_sat"]),
            memo=_text(r["memo"], 200),
            status=_one_of(r["status"], _STATUSES),
            received_sat=_sats(r["received_sat"]),
            confirmed_sat=_sats(r["confirmed_sat"]),
            created_at=_int(r["created_at"], 0),
            expires_at=_int(r["expires_at"], 0),
            settled_at=None if settled is None else _int(settled, 0),
            bip21=_text(r["bip21"], 200),
            confirmations_required=_int(r["confirmations_required"], 1, 144),
        )
    except _Invalid:
        raise ApiError("bad_response") from None
    if not uri_matches(inv.address, inv.amount_sat, inv.bip21):
        raise ApiError("bad_response")
    return inv


def parse_info(raw: Any) -> ServiceInfo:
    """Validate the service's description of itself. Raises ``ApiError('bad_response')``."""
    try:
        r = _exact(raw, _INFO_FIELDS)
        return ServiceInfo(
            name=_text(r["name"], 100),
            version=_text(r["version"], 40),
            network=_one_of(r["network"], _NETWORKS),
            public_invoicing=_bool(r["public_invoicing"]),
            pow_bits=_int(r["pow_bits"], 0, 64),
            pow_window_secs=_int(r["pow_window_secs"], 1),
            min_confirmations=_int(r["min_confirmations"], 1, 144),
            default_expiry_secs=_int(r["default_expiry_secs"], 60),
            max_expiry_secs=_int(r["max_expiry_secs"], 60),
            min_amount_sat=_sats(r["min_amount_sat"]),
            max_amount_sat=_sats(r["max_amount_sat"]),
            is_admin=_bool(r["is_admin"]),
        )
    except _Invalid:
        raise ApiError("bad_response") from None
