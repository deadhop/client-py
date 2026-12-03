"""The shared vectors: generated from the JavaScript client, so every client agrees."""

import json
from pathlib import Path

import pytest

from deadhop_client import (
    ApiError,
    challenge_work_bits,
    leading_zero_bits,
    normalise_answer,
    parse_challenge,
    parse_config,
    parse_info,
    parse_invoice,
)
from deadhop_client._errors import from_rpc_error

VECTORS = json.loads((Path(__file__).parent / "vectors.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", VECTORS["config"], ids=lambda c: c["name"])
def test_config(case: dict) -> None:
    if case["ok"]:
        config = parse_config(case["input"]["serverPubkey"], case["input"]["relays"])
        assert config.server_pubkey == case["serverPubkey"]
        assert list(config.relays) == case["input"]["relays"]
    else:
        with pytest.raises(ValueError, match="Invalid deadhop service config"):
            parse_config(case["input"]["serverPubkey"], case["input"]["relays"])


@pytest.mark.parametrize("case", VECTORS["invoice"], ids=lambda c: c["name"])
def test_invoice(case: dict) -> None:
    if case["ok"]:
        assert parse_invoice(case["value"]).id == case["value"]["id"]
    else:
        with pytest.raises(ApiError) as e:
            parse_invoice(case["value"])
        assert e.value.code == "bad_response"


@pytest.mark.parametrize("case", VECTORS["info"], ids=lambda c: c["name"])
def test_info(case: dict) -> None:
    if case["ok"]:
        assert parse_info(case["value"]).name == case["value"]["name"]
    else:
        with pytest.raises(ApiError) as e:
            parse_info(case["value"])
        assert e.value.code == "bad_response"


@pytest.mark.parametrize("case", VECTORS["errors"], ids=lambda c: str(c["error"].get("data")))
def test_errors(case: dict) -> None:
    e = from_rpc_error(case["error"])
    assert (e.code, e.message) == (case["code"], case["message"])
    assert (e.challenge is not None) == case["challenge"]
    if e.challenge is not None:
        assert e.challenge == parse_challenge(case["error"]["data"]["challenge"])


@pytest.mark.parametrize("case", VECTORS["challenge"], ids=lambda c: c["name"])
def test_challenge(case: dict) -> None:
    challenge = parse_challenge(case["value"])
    assert (challenge is not None) == case["ok"]
    if challenge is not None:
        assert challenge.token == case["value"]["token"]
        assert challenge.work_bits == case["value"].get("work_bits")
        assert (challenge.puzzle is None) == ("puzzle" not in case["value"])
        if challenge.puzzle is not None:
            assert challenge.puzzle.kind == case["value"]["puzzle"]["kind"]


@pytest.mark.parametrize("case", VECTORS["challenge_work"], ids=lambda c: c["nonce"])
def test_challenge_work(case: dict) -> None:
    assert challenge_work_bits(case["token"], case["nonce"]) == case["bits"]
    if "first_with" in case:
        # A miner counting up from 0 stops at exactly this nonce.
        n = 0
        while challenge_work_bits(case["token"], f"{n:x}") < case["first_with"]:
            n += 1
        assert f"{n:x}" == case["nonce"]


@pytest.mark.parametrize("case", VECTORS["answer_normalise"], ids=lambda c: f"{c['kind']}:{c['raw']}")
def test_answer_normalise(case: dict) -> None:
    assert normalise_answer(case["kind"], case["raw"]) == case["answer"]


@pytest.mark.parametrize("code", sorted(VECTORS["error_messages"]))
def test_error_messages(code: str) -> None:
    assert ApiError(code).message == VECTORS["error_messages"][code]  # type: ignore[arg-type]


@pytest.mark.parametrize("case", VECTORS["leading_zero_bits"], ids=lambda c: c["hex"][:4])
def test_leading_zero_bits(case: dict) -> None:
    assert leading_zero_bits(case["hex"]) == case["bits"]
