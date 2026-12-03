"""Spam checks: the challenge a busy service sends, its work, and puzzle answers.

While the service sees invoice spam, ``create_invoice`` from a key without a pass
fails with ``capacity`` and a challenge in ``error.data.challenge``. Anything that
does not match the format below exactly is ignored (the error stays a plain
``capacity``): an older or newer service must never break the client.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

PuzzleKind = Literal["characters", "upright", "odd", "count"]
"""What a puzzle asks: type the characters, turn the picture upright, pick the odd tiles, count shapes."""

PuzzleShape = Literal["circle", "square", "triangle"]
"""What a ``count`` puzzle counts."""

PuzzleInput = Literal["text", "turn", "choose", "number"]
"""How a puzzle is answered."""

MAX_CHALLENGE_BYTES = 16 * 1024
"""Largest challenge accepted, as compact JSON."""
TOKEN_BYTES = 108
"""Bytes a challenge token decodes to."""
TURN_STEPS = 24
"""Steps in a full turn of an ``upright`` puzzle."""

_URL_SAFE = re.compile(r"[A-Za-z0-9_-]*")
_STANDARD = re.compile(r"[A-Za-z0-9+/]*")
_NONCE = re.compile(r"[0-9a-f]{1,16}")


@dataclass(frozen=True, slots=True)
class Bitmap:
    """A greyscale picture: 2 bits a pixel (0 background, 1 noise, 2 secondary ink, 3 ink).

    4 pixels a byte, row-major with no row padding, first pixel in the high bits.
    ``px`` is standard base64 of exactly ``ceil(w * h / 4)`` bytes.
    """

    w: int
    h: int
    depth: int
    px: str

    def levels(self) -> bytes:
        """The grey level (0 to 3) of every pixel, row by row."""
        data = _decode_base64(self.px, url=False) or b""
        size = self.w * self.h
        return bytes((data[i >> 2] >> (6 - 2 * (i & 3))) & 3 for i in range(size))


@dataclass(frozen=True, slots=True)
class Puzzle:
    """The puzzle of a challenge. The service sends no prose: word it from ``kind`` and ``of``."""

    kind: PuzzleKind
    work_bits: int
    """Work needed together with an answer (0 to 28 bits)."""
    input: PuzzleInput
    of: PuzzleShape | None = None
    """``count`` only."""
    length: int | None = None
    """``characters``: how many to type (5)."""
    turn_steps: int | None = None
    """``upright``: one turn is ``360 / turn_steps`` degrees (24)."""
    choose: int | None = None
    """``odd``: how many tiles to pick (2)."""
    image: Bitmap | None = None
    """``characters``, ``upright`` and ``count``."""
    tiles: tuple[Bitmap, ...] | None = None
    """``odd``: exactly 12."""


@dataclass(frozen=True, slots=True)
class Challenge:
    """A spam check, from ``ApiError.challenge``."""

    v: int
    token: str
    """base64url of 108 bytes; the work is on these bytes. Valid for this key only, spent by its first answer."""
    expires_at: int
    work_bits: int | None
    """Work for the work route (16 to 28 bits); ``None`` when the route is off."""
    pass_secs: int
    """How long a passed check lets this key create invoices unchecked..."""
    pass_invoices: int
    """...and for how many (whichever ends first)."""
    retry: bool
    """True right after a wrong or spent answer."""
    puzzle: Puzzle | None
    """``None`` when puzzles are off; never ``None`` together with ``work_bits``."""


@dataclass(frozen=True, slots=True)
class ChallengeAnswer:
    """How a challenge is answered (``create_invoice``'s ``challenge`` argument)."""

    token: str
    nonce: str
    """1 to 16 lowercase hex characters (a big-endian u64)."""
    answer: str | None = None
    """The puzzle's answer (see :func:`normalise_answer`); ``None`` on the work route."""

    def to_json(self) -> dict[str, str]:
        out = {"token": self.token, "nonce": self.nonce}
        if self.answer is not None:
            out["answer"] = self.answer
        return out


def _decode_base64(text: str, *, url: bool) -> bytes | None:
    """Standard base64 with padding, or (``url``) base64url without. ``None`` for anything else."""
    body = text
    if not url:
        if len(text) % 4 != 0:
            return None
        trailing = len(text) - len(text.rstrip("="))
        if trailing:
            body = text[: -min(2, trailing)]
    if len(body) % 4 == 1 or not (_URL_SAFE if url else _STANDARD).fullmatch(body):
        return None
    padded = body + "=" * (-len(body) % 4)
    return base64.urlsafe_b64decode(padded) if url else base64.b64decode(padded)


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


def _is(v: Any, *allowed: str) -> Any:
    if not isinstance(v, str) or v not in allowed:
        raise _Invalid
    return v


def _fields(raw: Any, required: set[str], optional: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(raw, dict) or not required <= set(raw) <= required | (optional or set()):
        raise _Invalid
    return raw


def _bitmap(raw: Any) -> Bitmap:
    r = _fields(raw, {"w", "h", "depth", "px"})
    w, h = _int(r["w"], 16, 320), _int(r["h"], 16, 320)
    _int(r["depth"], 2, 2)
    px = r["px"]
    if not isinstance(px, str):
        raise _Invalid
    data = _decode_base64(px, url=False)
    if data is None or len(data) != -(-w * h // 4):
        raise _Invalid
    return Bitmap(w=w, h=h, depth=2, px=px)


def _puzzle(raw: Any) -> Puzzle:
    if not isinstance(raw, dict):
        raise _Invalid
    kind = raw.get("kind")
    if kind == "characters":
        r = _fields(raw, {"kind", "work_bits", "input", "image"}, {"length"})
        return Puzzle(
            kind="characters",
            work_bits=_int(r["work_bits"], 0, 28),
            input=_is(r["input"], "text"),
            length=_int(r["length"], 5, 5) if "length" in r else None,
            image=_bitmap(r["image"]),
        )
    if kind == "upright":
        r = _fields(raw, {"kind", "work_bits", "input", "image"}, {"turn"})
        steps = None
        if "turn" in r:
            steps = _int(_fields(r["turn"], {"steps"})["steps"], TURN_STEPS, TURN_STEPS)
        return Puzzle(
            kind="upright",
            work_bits=_int(r["work_bits"], 0, 28),
            input=_is(r["input"], "turn"),
            turn_steps=steps,
            image=_bitmap(r["image"]),
        )
    if kind == "odd":
        r = _fields(raw, {"kind", "work_bits", "input", "tiles"}, {"choose"})
        tiles = r["tiles"]
        if not isinstance(tiles, list) or len(tiles) != 12:
            raise _Invalid
        return Puzzle(
            kind="odd",
            work_bits=_int(r["work_bits"], 0, 28),
            input=_is(r["input"], "choose"),
            choose=_int(r["choose"], 2, 2) if "choose" in r else None,
            tiles=tuple(_bitmap(t) for t in tiles),
        )
    if kind == "count":
        r = _fields(raw, {"kind", "of", "work_bits", "input", "image"})
        return Puzzle(
            kind="count",
            of=_is(r["of"], "circle", "square", "triangle"),
            work_bits=_int(r["work_bits"], 0, 28),
            input=_is(r["input"], "number"),
            image=_bitmap(r["image"]),
        )
    raise _Invalid


def _small(raw: Any) -> bool:
    try:
        return len(json.dumps(raw, separators=(",", ":"), ensure_ascii=False)) <= MAX_CHALLENGE_BYTES
    except (TypeError, ValueError, RecursionError):
        return False


_CHALLENGE_FIELDS = {"v", "token", "expires_at", "pass_secs", "pass_invoices", "retry"}


def parse_challenge(raw: Any) -> Challenge | None:
    """Validate a challenge from ``error.data.challenge``. ``None`` when it is not exactly one.

    The same rules as ``@deadhop/client``'s ``ChallengeSchema``: no unknown or missing
    fields, every number in range, a token of 108 bytes, pictures that match their size,
    and at most 16 KB in all.
    """
    if not _small(raw):
        return None
    try:
        r = _fields(raw, _CHALLENGE_FIELDS, {"work_bits", "puzzle"})
        token = r["token"]
        if not isinstance(token, str) or len(token) > 256:
            raise _Invalid
        decoded = _decode_base64(token, url=True)
        if decoded is None or len(decoded) != TOKEN_BYTES:
            raise _Invalid
        retry = r["retry"]
        if not isinstance(retry, bool):
            raise _Invalid
        challenge = Challenge(
            v=_int(r["v"], 1, 1),
            token=token,
            expires_at=_int(r["expires_at"], 0),
            work_bits=_int(r["work_bits"], 16, 28) if "work_bits" in r else None,
            pass_secs=_int(r["pass_secs"], 0),
            pass_invoices=_int(r["pass_invoices"], 0),
            retry=retry,
            puzzle=_puzzle(r["puzzle"]) if "puzzle" in r else None,
        )
    except _Invalid:
        return None
    if challenge.work_bits is None and challenge.puzzle is None:
        return None
    return challenge


def token_bytes(token: str) -> bytes:
    """The bytes of a challenge token. Raises ``ValueError`` when it is not base64url of 108 bytes."""
    decoded = _decode_base64(token, url=True) if len(token) <= 256 else None
    if decoded is None or len(decoded) != TOKEN_BYTES:
        raise ValueError("The challenge token is malformed.")
    return decoded


def challenge_work_bits(token: str, nonce: str) -> int:
    """Leading zero bits of SHA-256(token bytes ‖ nonce as 8 big-endian bytes): the service's check.

    Raises ``ValueError`` for a malformed token or a nonce that is not 1 to 16 lowercase hex characters.
    """
    if not _NONCE.fullmatch(nonce):
        raise ValueError("The nonce must be 1 to 16 lowercase hex characters.")
    digest = hashlib.sha256(token_bytes(token) + int(nonce, 16).to_bytes(8, "big")).digest()
    return 256 - int.from_bytes(digest, "big").bit_length()


def normalise_answer(kind: PuzzleKind, raw: str) -> str:
    """An answer as the service compares it.

    ``characters`` without whitespace and in capitals; ``upright`` as steps 0 to 23;
    ``count`` as a plain number; ``odd`` as the tile numbers (from 0), ascending:
    ``2,10``. At most 16 characters.
    """
    text = raw.strip()
    if kind == "characters":
        out = re.sub(r"\s+", "", raw).upper()
    elif kind == "odd":
        tiles = {int(t) for t in re.split(r"[\s,]+", text) if re.fullmatch(r"[0-9]+", t)}
        out = ",".join(str(t) for t in sorted(tiles))
    elif re.fullmatch(r"-?[0-9]+", text):
        n = int(text)
        out = str(n % TURN_STEPS if kind == "upright" else n)
    else:
        out = text
    return out[:16]
