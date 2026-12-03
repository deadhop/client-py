"""NIP-13 proof of work, mined into the request event before it is signed."""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time

import nostr_sdk

from ._challenge import token_bytes
from ._errors import ApiError

MAX_POW_BITS = 28
"""Most work the client attempts by default. Each bit doubles the time."""


class PowError(Exception):
    """Raised when the required work cannot be produced here."""


def leading_zero_bits(hex_id: str) -> int:
    """Number of leading zero bits of a hex string."""
    bits = 0
    for ch in hex_id:
        nibble = int(ch, 16)
        if nibble == 0:
            bits += 4
            continue
        bits += 4 - nibble.bit_length()
        break
    return bits


def committed_bits(event: nostr_sdk.UnsignedEvent) -> int | None:
    """Difficulty the event's ``nonce`` tag commits to, if any."""
    for tag in event.tags():
        t = tag.to_vec()
        if len(t) >= 3 and t[0] == "nonce":
            try:
                return int(t[2])
            except ValueError:
                return None
    return None


async def mine(event: nostr_sdk.UnsignedEvent, bits: int, max_bits: int = MAX_POW_BITS) -> nostr_sdk.UnsignedEvent:
    """Return ``event`` with a ``nonce`` tag that gives its id ``bits`` leading zero bits.

    Runs in a worker thread so the event loop stays responsive.
    """
    if bits > max_bits:
        raise PowError(f"The service asks for {bits} bits of proof of work; this client stops at {max_bits}.")
    mined = await asyncio.to_thread(event.mine, nostr_sdk.SingleThreadPow(), bits)
    # Never sign (and send) an event the service would refuse.
    committed = committed_bits(mined)
    if (
        mined.kind().as_u16() != event.kind().as_u16()
        or mined.content() != event.content()
        or committed is None
        or committed < bits
        or leading_zero_bits(mined.id().to_hex()) < bits
    ):
        raise PowError("The miner returned an event without the required work.")
    return mined


_SLICE = 8192
"""Hashes between checks for a stop or the deadline."""


def _search(token: bytes, bits: int, stop: threading.Event, deadline: float | None) -> int | None:
    """The first nonce from 0 up with ``bits`` (at most 32) of work on ``token``, or ``None`` when stopped."""
    base = hashlib.sha256(token)
    shift = 32 - bits
    start = 0
    while True:
        for n in range(start, start + _SLICE):
            h = base.copy()
            h.update(n.to_bytes(8, "big"))
            if int.from_bytes(h.digest()[:4], "big") >> shift == 0:
                return n
        start += _SLICE
        if stop.is_set() or (deadline is not None and time.monotonic() >= deadline):
            return None


async def solve_work(token: str, bits: int, *, deadline: float | None = None) -> str:
    """Find a nonce that makes SHA-256(token bytes ‖ nonce as 8 big-endian bytes) start with ``bits`` zero bits.

    Returns the nonce as ``create_invoice``'s ``challenge.nonce`` takes it: lowercase hex.
    Runs in a worker thread, on one core. A thread cannot be cancelled, so it stops at
    its next check when the awaiting task is cancelled, or at ``deadline`` (a
    :func:`time.monotonic` value).

    :raises ApiError: ``pow_failed`` for more than ``MAX_POW_BITS`` bits, a malformed
        token, or a deadline passed before the work was done.
    """
    if isinstance(bits, bool) or not isinstance(bits, int) or not 0 <= bits <= MAX_POW_BITS:
        raise ApiError("pow_failed", f"The service asks for {bits} bits of work; this client stops at {MAX_POW_BITS}.")
    try:
        data = token_bytes(token)
    except ValueError as e:
        raise ApiError("pow_failed", str(e)) from None
    stop = threading.Event()
    try:
        nonce = await asyncio.to_thread(_search, data, bits, stop, deadline)
    finally:
        # Cancelled, or finished: either way the thread must not go on.
        stop.set()
    if nonce is None:
        raise ApiError("pow_failed", "The work was not done before the deadline.")
    return f"{nonce:x}"
