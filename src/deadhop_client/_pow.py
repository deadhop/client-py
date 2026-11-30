"""NIP-13 proof of work, mined into the request event before it is signed."""

from __future__ import annotations

import asyncio

import nostr_sdk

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
