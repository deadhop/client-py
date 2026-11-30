"""The shared vectors: generated from the JavaScript client, so every client agrees."""

import json
from pathlib import Path

import pytest

from deadhop_client import ApiError, leading_zero_bits, parse_config, parse_info, parse_invoice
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


@pytest.mark.parametrize("code", sorted(VECTORS["error_messages"]))
def test_error_messages(code: str) -> None:
    assert ApiError(code).message == VECTORS["error_messages"][code]  # type: ignore[arg-type]


@pytest.mark.parametrize("case", VECTORS["leading_zero_bits"], ids=lambda c: c["hex"][:4])
def test_leading_zero_bits(case: dict) -> None:
    assert leading_zero_bits(case["hex"]) == case["bits"]
