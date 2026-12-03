"""Spam checks: the work, and create_invoice answering a check."""

from __future__ import annotations

import asyncio
import base64
import sys
import time
from typing import Any

import pytest

from deadhop_client import (
    MAX_CHALLENGE_RETRIES,
    ApiError,
    Challenge,
    ChallengeAnswer,
    Deadhop,
    challenge_work_bits,
    parse_challenge,
    solve_work,
)
from tests.fake_service import FakeService, invoice, tool_result

TOKEN = base64.urlsafe_b64encode(bytes(range(108))).decode().rstrip("=")
BITMAP = {"w": 16, "h": 16, "depth": 2, "px": base64.b64encode(bytes(64)).decode()}


def challenge(**over: Any) -> dict[str, Any]:
    base = {
        "v": 1,
        "token": TOKEN,
        "expires_at": 1700000300,
        "work_bits": 16,
        "pass_secs": 600,
        "pass_invoices": 3,
        "retry": False,
    }
    return {**base, **over}


def capacity(check: Any) -> dict[str, Any]:
    data = {"code": "capacity", "challenge": check}
    return {"__error__": {"code": -32007, "message": "a check is needed: see data.challenge", "data": data}}


@pytest.fixture
async def service():
    async with FakeService() as s:
        yield s


def client(s: FakeService, **kw: Any) -> Deadhop:
    kw.setdefault("connect_timeout", 3)
    kw.setdefault("call_timeout", 5)
    return Deadhop(s.pubkey, [s.url], **kw)


def script(service: FakeService, *replies: dict[str, Any]) -> None:
    """``create_invoice`` answers with ``replies`` in turn, then the last one forever."""
    queue = list(replies)

    def reply(message: dict[str, Any], _: Any) -> dict[str, Any]:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    service.tools["create_invoice"] = reply


def creates(service: FakeService) -> list[tuple[dict[str, Any], Any]]:
    return [
        (m["params"]["arguments"], ev)
        for m, ev in service.requests
        if m.get("method") == "tools/call" and m["params"]["name"] == "create_invoice"
    ]


async def test_the_work_route_is_taken_by_itself(service: FakeService) -> None:
    script(service, capacity(challenge()), tool_result(invoice()))
    async with client(service) as d:
        inv = await d.create_invoice(50_000, memo="table 4")
    assert inv.id == invoice()["id"]
    (first, first_ev), (second, second_ev) = creates(service)
    assert first == {"amount_sat": 50_000, "memo": "table 4"}
    assert set(second) == {"amount_sat", "memo", "challenge"}
    assert second["challenge"]["token"] == TOKEN
    assert set(second["challenge"]) == {"token", "nonce"}
    assert challenge_work_bits(TOKEN, second["challenge"]["nonce"]) >= 16
    # A fresh request, with the proof of work every request has.
    assert second_ev.id() != first_ev.id()
    assert service.work_of(second_ev) >= 8
    assert any(t.to_vec()[0] == "nonce" and t.to_vec()[2] == "8" for t in second_ev.tags())


async def test_the_hook_answers(service: FakeService) -> None:
    script(
        service,
        capacity(
            challenge(puzzle={"kind": "count", "of": "circle", "work_bits": 0, "input": "number", "image": BITMAP})
        ),
        tool_result(invoice()),
    )
    seen: list[Challenge] = []

    async def hook(c: Challenge) -> ChallengeAnswer:
        seen.append(c)
        return ChallengeAnswer(c.token, "ab", "7")

    async with client(service, on_challenge=hook) as d:
        await d.create_invoice(50_000)
    assert len(seen) == 1 and seen[0].puzzle is not None and seen[0].puzzle.of == "circle"
    assert creates(service)[1][0] == {"amount_sat": 50_000, "challenge": {"token": TOKEN, "nonce": "ab", "answer": "7"}}


async def test_a_hook_per_call_wins(service: FakeService) -> None:
    script(service, capacity(challenge()), tool_result(invoice()))

    async def never(c: Challenge) -> ChallengeAnswer:
        raise AssertionError("the client's hook was called")

    async def mine(c: Challenge) -> ChallengeAnswer:
        return ChallengeAnswer(c.token, "1")

    async with client(service, on_challenge=never) as d:
        await d.create_invoice(50_000, on_challenge=mine)
    assert creates(service)[1][0]["challenge"] == {"token": TOKEN, "nonce": "1"}


async def test_a_declined_check_is_a_capacity_error_with_it(service: FakeService) -> None:
    script(service, capacity(challenge()))

    async def decline(c: Challenge) -> None:
        return None

    async with client(service, on_challenge=decline) as d:
        with pytest.raises(ApiError) as e:
            await d.create_invoice(50_000)
    assert e.value.code == "capacity"
    assert e.value.challenge == parse_challenge(challenge())
    assert len(creates(service)) == 1


async def test_a_hook_error_is_raised_as_it_is(service: FakeService) -> None:
    script(service, capacity(challenge()))

    async def broken(c: Challenge) -> None:
        raise RuntimeError("no")

    async with client(service, on_challenge=broken) as d:
        with pytest.raises(RuntimeError, match="no"):
            await d.create_invoice(50_000)


async def test_too_much_work_is_left_to_the_caller(service: FakeService) -> None:
    script(service, capacity(challenge(work_bits=16)))
    async with client(service, max_pow_bits=15) as d:
        with pytest.raises(ApiError) as e:
            await d.create_invoice(50_000)
    assert e.value.code == "capacity"
    assert e.value.challenge is not None and e.value.challenge.work_bits == 16
    assert len(creates(service)) == 1


async def test_a_puzzle_without_a_work_route_is_left_to_the_caller(service: FakeService) -> None:
    puzzle = {"kind": "upright", "work_bits": 20, "input": "turn", "image": BITMAP}
    check = {k: v for k, v in challenge(puzzle=puzzle).items() if k != "work_bits"}
    script(service, capacity(check))
    async with client(service) as d:
        with pytest.raises(ApiError) as e:
            await d.create_invoice(50_000)
    assert e.value.challenge is not None and e.value.challenge.puzzle is not None
    assert e.value.challenge.puzzle.turn_steps is None
    assert len(creates(service)) == 1


async def test_a_malformed_check_is_a_plain_capacity_error(service: FakeService) -> None:
    for bad in (challenge(v=2), challenge(extra=1), challenge(retry=None), "nope", None):
        script(service, capacity(bad))
        async with client(service) as d:
            with pytest.raises(ApiError) as e:
                await d.create_invoice(50_000)
        assert (e.value.code, e.value.challenge) == ("capacity", None)
        assert e.value.message == "The service is busy. Try again later."


async def test_retries_stop_after_two_answers(service: FakeService) -> None:
    script(service, capacity(challenge(retry=True)))
    calls = 0

    async def hook(c: Challenge) -> ChallengeAnswer:
        nonlocal calls
        calls += 1
        return ChallengeAnswer(c.token, "0")

    async with client(service, on_challenge=hook) as d:
        with pytest.raises(ApiError) as e:
            await d.create_invoice(50_000)
    assert e.value.challenge is not None and e.value.challenge.retry
    assert calls == MAX_CHALLENGE_RETRIES == 2
    assert len(creates(service)) == 3


async def test_the_retry_answers_the_latest_check(service: FakeService) -> None:
    other = TOKEN[:-4] + "AAAA"
    script(service, capacity(challenge()), capacity(challenge(token=other, retry=True)), tool_result(invoice()))
    async with client(service) as d:
        await d.create_invoice(50_000)
    sent = [args.get("challenge", {}).get("token") for args, _ in creates(service)]
    assert sent == [None, TOKEN, other]


async def test_cancelling_create_invoice_stops_the_work(service: FakeService) -> None:
    script(service, capacity(challenge(work_bits=28)))
    async with client(service) as d:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(d.create_invoice(50_000), 0.5)
    await stopped()


async def stopped() -> None:
    """Waits until no thread is mining any more."""
    for _ in range(100):
        if not any(f.f_code.co_name == "_search" for f in sys._current_frames().values()):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the work went on")


async def test_solve_work_is_the_first_nonce_and_stops() -> None:
    assert await solve_work(TOKEN, 0) == "0"
    nonce = await solve_work(TOKEN, 8)
    assert challenge_work_bits(TOKEN, nonce) >= 8
    assert all(challenge_work_bits(TOKEN, f"{n:x}") < 8 for n in range(int(nonce, 16)))
    task = asyncio.ensure_future(solve_work(TOKEN, 28))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await stopped()


async def test_solve_work_deadline_and_refusals() -> None:
    started = time.monotonic()
    with pytest.raises(ApiError) as e:
        await solve_work(TOKEN, 28, deadline=started + 0.1)
    assert e.value.code == "pow_failed"
    assert time.monotonic() - started < 2
    for token, bits in ((TOKEN, 29), (TOKEN, -1), (TOKEN[1:], 8), (TOKEN + "=", 8)):
        with pytest.raises(ApiError) as e:
            await solve_work(token, bits)
        assert e.value.code == "pow_failed"
    with pytest.raises(ValueError):
        challenge_work_bits(TOKEN, "0A")
    with pytest.raises(ValueError):
        challenge_work_bits(TOKEN, "1" * 17)


def test_bitmap_levels() -> None:
    check = parse_challenge(
        challenge(
            puzzle={
                "kind": "characters",
                "work_bits": 0,
                "input": "text",
                "image": {**BITMAP, "px": base64.b64encode(bytes([0b00011011]) + bytes(63)).decode()},
            }
        )
    )
    assert check is not None and check.puzzle is not None and check.puzzle.image is not None
    levels = check.puzzle.image.levels()
    assert len(levels) == 256
    assert levels[:5] == bytes([0, 1, 2, 3, 0])


def test_strict_fields() -> None:
    assert parse_challenge(challenge()) is not None
    assert parse_challenge(challenge(work_bits=None)) is None
    assert parse_challenge(challenge(v=True)) is None
    assert parse_challenge(challenge(retry=1)) is None
    assert parse_challenge({k: v for k, v in challenge().items() if k != "pass_secs"}) is None
    assert parse_challenge(challenge(token=TOKEN + "\n")) is None
    assert parse_challenge(challenge(token=TOKEN.replace("A", "+"))) is None
    odd = {"kind": "odd", "work_bits": 0, "input": "choose", "tiles": [BITMAP] * 12}
    assert parse_challenge(challenge(puzzle=odd)) is not None
    assert parse_challenge(challenge(puzzle={**odd, "choose": 2})) is not None
    assert parse_challenge(challenge(puzzle={**odd, "choose": 3})) is None
    assert parse_challenge(challenge(puzzle={**odd, "image": BITMAP})) is None
    assert parse_challenge(challenge(puzzle={**odd, "of": "circle"})) is None
    padded = {**BITMAP, "px": base64.b64encode(bytes(10)).decode()}  # 16x16 needs 64 bytes
    assert parse_challenge(challenge(puzzle={**odd, "tiles": [padded] * 12})) is None
    upright = {"kind": "upright", "work_bits": 0, "input": "turn", "image": BITMAP}
    assert parse_challenge(challenge(puzzle={**upright, "turn": {"steps": 24}})) is not None
    assert parse_challenge(challenge(puzzle={**upright, "turn": {"steps": 12}})) is None
    assert parse_challenge(challenge(puzzle={**upright, "turn": None})) is None
    assert parse_challenge(challenge(puzzle={**upright, "input": "text"})) is None


async def test_solve_work_finds_the_vectors_first_nonces() -> None:
    from tests.test_vectors import VECTORS

    firsts = [c for c in VECTORS["challenge_work"] if "first_with" in c]
    assert len(firsts) == 3
    for case in firsts:
        assert await solve_work(case["token"], case["first_with"]) == case["nonce"]
