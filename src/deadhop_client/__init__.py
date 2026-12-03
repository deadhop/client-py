"""Python client for deadhop: create bitcoin invoices over ContextVM (Nostr) and follow them until paid."""

from ._challenge import (
    MAX_CHALLENGE_BYTES,
    TOKEN_BYTES,
    TURN_STEPS,
    Bitmap,
    Challenge,
    ChallengeAnswer,
    Puzzle,
    PuzzleInput,
    PuzzleKind,
    PuzzleShape,
    challenge_work_bits,
    normalise_answer,
    parse_challenge,
)
from ._client import CALL_TIMEOUT, CONNECT_TIMEOUT, MAX_CHALLENGE_RETRIES, Deadhop, OnChallenge, __version__
from ._config import ServiceConfig, normalize_pubkey, parse_config
from ._errors import ERROR_CODES, ApiError, ErrorCode
from ._models import Invoice, InvoiceStatus, Network, ServiceInfo, parse_info, parse_invoice, uri_matches
from ._pow import MAX_POW_BITS, leading_zero_bits, solve_work

__all__ = [
    "CALL_TIMEOUT",
    "CONNECT_TIMEOUT",
    "ERROR_CODES",
    "MAX_CHALLENGE_BYTES",
    "MAX_CHALLENGE_RETRIES",
    "MAX_POW_BITS",
    "TOKEN_BYTES",
    "TURN_STEPS",
    "ApiError",
    "Bitmap",
    "Challenge",
    "ChallengeAnswer",
    "Deadhop",
    "ErrorCode",
    "Invoice",
    "InvoiceStatus",
    "Network",
    "OnChallenge",
    "Puzzle",
    "PuzzleInput",
    "PuzzleKind",
    "PuzzleShape",
    "ServiceConfig",
    "ServiceInfo",
    "__version__",
    "challenge_work_bits",
    "leading_zero_bits",
    "normalise_answer",
    "normalize_pubkey",
    "parse_challenge",
    "parse_config",
    "parse_info",
    "parse_invoice",
    "solve_work",
    "uri_matches",
]
