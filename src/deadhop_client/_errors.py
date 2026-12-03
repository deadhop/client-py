"""Every failure the client reports: an ``ApiError`` with a stable ``code``."""

from __future__ import annotations

import re
from typing import Literal, get_args

from ._challenge import Challenge, parse_challenge

ErrorCode = Literal[
    "invalid_params",
    "unauthorized",
    "not_found",
    "pow_rejected",
    "rate_limited",
    "capacity",
    "paused",
    "internal",
    "bad_response",
    "pow_failed",
    "timeout",
    "network",
]
"""Why a call failed. The first eight come from the service itself."""

ERROR_CODES: tuple[str, ...] = get_args(ErrorCode)
_SERVER_CODES = ERROR_CODES[:8]

_MESSAGES: dict[str, str] = {
    "invalid_params": "The service rejected the request as invalid.",
    "unauthorized": "This key is not allowed to do that.",
    "not_found": "Invoice not found.",
    "pow_rejected": "Proof of work was rejected. Check that your clock is correct and try again.",
    "rate_limited": "Too many requests. Wait a minute and try again.",
    "capacity": "The service is busy. Try again later.",
    "paused": "Invoicing is stopped by the operator.",
    "internal": "The service had an internal error.",
    "bad_response": "The service sent a response this app does not understand.",
    "pow_failed": "Could not compute the proof of work.",
    "network": "Could not reach the service.",
    "timeout": "The service did not answer. It may be offline, still starting, or not listening on these relays.",
}


class ApiError(Exception):
    """A failed call, with a stable ``code`` and a message fit to show to people."""

    code: ErrorCode
    challenge: Challenge | None
    """With ``capacity`` only: the spam check that lets this request through. ``None`` when
    the service is simply busy, or sent a check this client does not understand."""

    def __init__(self, code: ErrorCode, detail: str | None = None, challenge: Challenge | None = None) -> None:
        self.code = code
        self.challenge = challenge
        super().__init__(f"{_MESSAGES[code]} ({detail})" if detail else _MESSAGES[code])

    @property
    def message(self) -> str:
        return str(self)


def _reason(message: object) -> str | None:
    """Why the service refused a request, in its own words, without protocol prefixes."""
    if not isinstance(message, str):
        return None
    reason = re.sub(r"^MCP error -?\d+:\s*", "", message)
    reason = re.sub(r"^invalid parameters:\s*", "", reason).strip()
    return reason[:300] if reason else None


def from_rpc_error(error: object) -> ApiError:
    """Map a JSON-RPC error object from the service to an ``ApiError``.

    Only the reason given for invalid parameters is shown; every other code keeps
    its fixed text, so nothing else the service says reaches the caller.
    """
    data = error.get("data") if isinstance(error, dict) else None
    code = data.get("code") if isinstance(data, dict) else None
    if code == "invalid_params":
        return ApiError("invalid_params", _reason(error.get("message") if isinstance(error, dict) else None))
    if code == "capacity":
        # Anything but a well-formed check leaves a plain ``capacity``.
        return ApiError(
            "capacity", challenge=parse_challenge(data.get("challenge") if isinstance(data, dict) else None)
        )
    if isinstance(code, str) and code in _SERVER_CODES:
        return ApiError(code)  # type: ignore[arg-type]
    return ApiError("network")
