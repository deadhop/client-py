"""The client against an in-process relay and service."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import nostr_sdk
import pytest

from deadhop_client import ApiError, Deadhop
from tests.fake_service import FakeService, info, invoice, settle, tool_result


@pytest.fixture
async def service():
    async with FakeService() as s:
        yield s


def client(s: FakeService, **kw: Any) -> Deadhop:
    kw.setdefault("connect_timeout", 3)
    kw.setdefault("call_timeout", 2)
    return Deadhop(s.pubkey, [s.url], **kw)


async def test_handshake_then_info(service: FakeService) -> None:
    async with client(service) as d:
        got = await d.info()
        assert got.pow_bits == 8
        methods = [m.get("method") for m, _ in service.requests]
        assert methods == ["initialize", "notifications/initialized", "tools/call"]
        assert service.requests[2][0]["params"] == {"name": "get_info", "arguments": {}}
        # Signed by the caller's key, never by the throwaway wrap key.
        assert all(ev.author().to_hex() == d.pubkey for _, ev in service.requests)


async def test_guest_create_mines_the_work_asked_for(service: FakeService) -> None:
    async with client(service) as d:
        inv = await d.create_invoice(50_000, memo="table 4")
        assert inv.id == invoice()["id"]
        message, event = service.requests[-1]
        assert message["params"] == {"name": "create_invoice", "arguments": {"amount_sat": 50_000, "memo": "table 4"}}
        assert service.work_of(event) >= 8
        assert any(t.to_vec()[0] == "nonce" and t.to_vec()[2] == "8" for t in event.tags())
        # Only invoice creation costs work.
        service.tools["get_invoice"] = tool_result(invoice())
        await d.get_invoice(inv.id)
        assert not any(t.to_vec()[0] == "nonce" for t in service.requests[-1][1].tags())


async def test_operators_do_not_mine(service: FakeService) -> None:
    service.tools["get_info"] = tool_result(info(is_admin=True, pow_bits=20))
    async with client(service, secret_key="01" * 32) as d:
        await d.create_invoice(50_000)
        _, event = service.requests[-1]
        assert not any(t.to_vec()[0] == "nonce" for t in event.tags())
        assert d.pubkey == nostr_sdk.Keys.parse("01" * 32).public_key().to_hex()


async def test_too_much_work_is_refused_before_sending(service: FakeService) -> None:
    service.tools["get_info"] = tool_result(info(pow_bits=30))
    async with client(service) as d:
        with pytest.raises(ApiError) as e:
            await d.create_invoice(50_000)
        assert e.value.code == "pow_failed"
        assert "30 bits" in e.value.message
        assert [m["params"]["name"] for m, _ in service.requests if m.get("method") == "tools/call"] == ["get_info"]


async def test_answers_about_something_else_are_refused(service: FakeService) -> None:
    async with client(service) as d:
        with pytest.raises(ApiError) as e:
            await d.create_invoice(49_999)
        assert e.value.code == "bad_response"
        service.tools["get_invoice"] = tool_result(invoice())
        with pytest.raises(ApiError) as e:
            await d.get_invoice("f" * 32)
        assert e.value.code == "bad_response"


async def test_invalid_answers_are_refused(service: FakeService) -> None:
    service.tools["get_invoice"] = tool_result({**invoice(), "evil": True})
    async with client(service) as d:
        with pytest.raises(ApiError) as e:
            await d.get_invoice(invoice()["id"])
        assert e.value.code == "bad_response"


async def test_service_errors_keep_their_code(service: FakeService) -> None:
    service.tools["get_invoice"] = {"__error__": {"code": -32004, "message": "secret", "data": {"code": "not_found"}}}
    service.tools["create_invoice"] = {
        "__error__": {
            "code": -32602,
            "message": "invalid parameters: amount below minimum",
            "data": {"code": "invalid_params"},
        }
    }
    async with client(service) as d:
        with pytest.raises(ApiError) as e:
            await d.get_invoice(invoice()["id"])
        assert (e.value.code, e.value.message) == ("not_found", "Invoice not found.")
        with pytest.raises(ApiError) as e:
            await d.create_invoice(1)
        assert e.value.message == "The service rejected the request as invalid. (amount below minimum)"


async def test_tool_level_errors_are_invalid_params(service: FakeService) -> None:
    service.tools["get_invoice"] = {"content": [{"type": "text", "text": "x"}], "isError": True}
    async with client(service) as d:
        with pytest.raises(ApiError) as e:
            await d.get_invoice(invoice()["id"])
        assert e.value.code == "invalid_params"


async def forged(service: FakeService, make: Any) -> ApiError:
    """Every reply from `make` is the only answer the client gets."""
    service.tools["get_invoice"] = tool_result(invoice())
    async with client(service) as d:
        await d.info()
        service.answer_with = make
        with pytest.raises(ApiError) as e:
            await d.get_invoice(invoice()["id"])
        return e.value


async def test_a_reply_signed_by_someone_else_is_ignored(service: FakeService) -> None:
    stranger = nostr_sdk.Keys.generate()
    err = await forged(
        service,
        lambda m, ev: [
            service.reply_event(
                ev,
                {"jsonrpc": "2.0", "id": m["id"], "result": tool_result(invoice(status="confirmed"))},
                signer=stranger,
            )
        ],
    )
    assert err.code == "timeout"


async def test_a_tampered_reply_is_ignored(service: FakeService) -> None:
    def tampered(m: dict[str, Any], ev: nostr_sdk.Event) -> list[str]:
        # The service's signed reply with its body changed afterwards.
        client_pk = ev.author()
        reply = (
            nostr_sdk.EventBuilder(
                nostr_sdk.Kind(25910), json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": tool_result(invoice())})
            )
            .tags([nostr_sdk.Tag.parse(["p", client_pk.to_hex()]), nostr_sdk.Tag.parse(["e", ev.id().to_hex()])])
            .finalize(service.keys)
        )
        inner = json.loads(reply.as_json())
        inner["content"] = inner["content"].replace("pending", "confirmed")
        eph = nostr_sdk.Keys.generate()
        sealed = nostr_sdk.nip44_encrypt(eph.secret_key(), client_pk, json.dumps(inner), nostr_sdk.Nip44Version.V2)
        wrap = nostr_sdk.EventBuilder(nostr_sdk.Kind(21059), sealed).tags(
            [nostr_sdk.Tag.parse(["p", client_pk.to_hex()])]
        )
        return [wrap.finalize(eph).as_json()]

    assert (await forged(service, tampered)).code == "timeout"


async def test_a_reply_to_another_request_is_ignored(service: FakeService) -> None:
    err = await forged(service, lambda m, ev: [service.reply_event(ev, service.result_for(m), e_tag="ab" * 32)])
    assert err.code == "timeout"


async def test_persistent_gift_wraps_are_accepted_too(service: FakeService) -> None:
    service.tools["get_invoice"] = tool_result(invoice(status="detected"))
    async with client(service) as d:
        await d.info()
        service.answer_with = lambda m, ev: [service.reply_event(ev, service.result_for(m), kind=1059)]
        assert (await d.get_invoice(invoice()["id"])).status == "detected"


async def test_a_duplicate_reply_changes_nothing(service: FakeService) -> None:
    service.tools["get_invoice"] = tool_result(invoice())
    async with client(service) as d:
        await d.info()
        service.answer_with = lambda m, ev: [service.reply_event(ev, service.result_for(m))] * 2
        assert (await d.get_invoice(invoice()["id"])).status == "pending"


async def test_a_relay_refusal_is_a_network_error(service: FakeService) -> None:
    service.refuse = "blocked: not on the whitelist"
    async with client(service) as d:
        with pytest.raises(ApiError) as e:
            await d.info()
        assert e.value.code == "network"
        assert "not on the whitelist" in e.value.message


async def test_no_relay_is_a_network_error_and_is_not_remembered(service: FakeService) -> None:
    d = Deadhop(service.pubkey, ["ws://127.0.0.1:1"], connect_timeout=8)
    with pytest.raises(ApiError) as e:
        await d.info()
    assert e.value.code == "network"
    assert d._session is None
    await d.close()


async def test_silence_is_a_timeout(service: FakeService) -> None:
    service.answer_with = lambda m, ev: []
    d = client(service, connect_timeout=0.5)
    with pytest.raises(ApiError) as e:
        await d.info()
    assert e.value.code == "timeout"
    await d.close()


async def test_wait_for_invoice_polls_until_settled(service: FakeService) -> None:
    statuses = iter(["pending", "detected", "confirmed"])
    service.tools["get_invoice"] = lambda m, _: tool_result(invoice(status=next(statuses)))
    async with client(service) as d:
        inv = await d.wait_for_invoice(invoice()["id"], interval=0.01)
        assert inv.status == "confirmed"
        assert sum(1 for m, _ in service.requests if m.get("params", {}).get("name") == "get_invoice") == 3


async def test_wait_for_invoice_waits_past_expiry_for_a_late_payment(service: FakeService) -> None:
    # The service keeps watching an expired invoice: a late payment still confirms it.
    statuses = iter(["expired", "expired", "confirmed"])
    service.tools["get_invoice"] = lambda m, _: tool_result(invoice(status=next(statuses)))
    async with client(service) as d:
        assert (await d.wait_for_invoice(invoice()["id"], until=("confirmed",), interval=0.01)).status == "confirmed"


async def test_wait_for_invoice_returns_expired_by_default_and_times_out(service: FakeService) -> None:
    service.tools["get_invoice"] = tool_result(invoice(status="expired"))
    async with client(service) as d:
        assert (await d.wait_for_invoice(invoice()["id"])).status == "expired"
        service.tools["get_invoice"] = tool_result(invoice())
        with pytest.raises(ApiError) as e:
            await d.wait_for_invoice(invoice()["id"], interval=0.05, timeout=0.1)
        assert e.value.code == "timeout"


async def test_close_and_reopen(service: FakeService) -> None:
    d = client(service)
    await d.info()
    await d.close()
    await d.close()
    assert (await d.info()).name == "deadhop"
    await d.close()


def test_bad_config_and_secret() -> None:
    with pytest.raises(ValueError, match="service config"):
        Deadhop("nope", ["wss://relay.example.com"])
    with pytest.raises(ValueError, match="nsec or a 64-character hex"):
        Deadhop("01" * 32, ["wss://relay.example.com"], secret_key="npub1xyz")


def test_nsec_and_hex_secret_give_the_same_key() -> None:
    keys = nostr_sdk.Keys.generate()
    a = Deadhop("01" * 32, ["wss://r.example.com"], secret_key=keys.secret_key().to_bech32())
    b = Deadhop("01" * 32, ["wss://r.example.com"], secret_key=keys.secret_key().to_hex().upper())
    assert a.pubkey == b.pubkey == keys.public_key().to_hex()


def test_a_server_key_off_the_curve_is_refused() -> None:
    # 64 hex characters, but x = 2^256 - 1 is no point's x coordinate.
    with pytest.raises(ValueError, match="server key"):
        Deadhop("ff" * 32, ["wss://relay.example.com"])


async def test_a_failed_connect_is_forgotten_even_when_its_caller_gave_up(service: FakeService) -> None:
    service.answer_with = lambda m, ev: []
    d = client(service, connect_timeout=0.3)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(d.info(), 0.05)
    await asyncio.sleep(0.5)  # the abandoned connect times out on its own
    service.answer_with = None
    assert (await d.info()).name == "deadhop"
    await d.close()


async def test_concurrent_calls_after_a_dropped_relay_reconnect_once(service: FakeService) -> None:
    service.tools["get_invoice"] = tool_result(invoice())
    async with client(service) as d:
        await d.info()
        for ws in list(service.clients):
            await ws.close()
        await settle()
        before = service.connections
        got = await asyncio.gather(*(d.get_invoice(invoice()["id"]) for _ in range(20)))
        assert {i.id for i in got} == {invoice()["id"]}
        assert service.connections == before + 1


async def test_a_hanging_relay_does_not_slow_calls_down(service: FakeService) -> None:
    # Accepts TCP connections and never answers the websocket handshake.
    held: list[asyncio.StreamWriter] = []

    async def hold(_: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        held.append(w)  # keep the connection open, silent

    hang = await asyncio.start_server(hold, "127.0.0.1", 0)
    port = hang.sockets[0].getsockname()[1]
    service.tools["get_invoice"] = tool_result(invoice())
    d = Deadhop(service.pubkey, [service.url, f"ws://127.0.0.1:{port}"], connect_timeout=2, call_timeout=2)
    try:
        await d.info()
        start = time.monotonic()
        for _ in range(3):
            await d.get_invoice(invoice()["id"])
        assert time.monotonic() - start < 1.0
    finally:
        await d.close()
        for w in held:
            w.close()
        hang.close()


# ── NIP-42 ───────────────────────────────────────────────────────────────


def auth_tags(raw: dict[str, Any]) -> dict[str, str]:
    return {t[0]: t[1] for t in raw["tags"]}


async def test_answers_auth_with_its_own_key_and_gets_held_replies(service: FakeService) -> None:
    service.auth = True
    service.tools["get_invoice"] = tool_result(invoice())
    async with client(service) as d:
        assert (await d.info()).name == "deadhop"
        assert len(service.auths) == 1
        raw = service.auths[0]
        assert nostr_sdk.Event.from_json(json.dumps(raw)).verify()
        assert raw["kind"] == 22242 and raw["content"] == ""
        assert raw["pubkey"] == d.pubkey
        assert auth_tags(raw) == {"relay": service.url, "challenge": next(iter(service.challenges.values()))}
        assert all(ev.author().to_hex() == d.pubkey for _, ev in service.requests)
        # A new connection gets a new challenge, answered again.
        for ws in list(service.clients):
            await ws.close()
        await settle()
        await d.get_invoice(invoice()["id"])
        assert len(service.auths) == 2
        assert auth_tags(service.auths[1])["challenge"] != auth_tags(service.auths[0])["challenge"]
        assert len(service.reqs) == 2


async def test_a_relay_that_never_asks_gets_no_auth(service: FakeService) -> None:
    async with client(service) as d:
        assert (await d.info()).name == "deadhop"
    assert service.auths == []
    assert len(service.reqs) == 1


async def test_auth_required_closed_resubscribes_once_after_answering(service: FakeService) -> None:
    # The relay closes the first REQ before it has sent its challenge.
    service.auth = True
    service.challenge_after_req = True
    service.close_unauthed = "once"
    async with client(service) as d:
        assert (await d.info()).name == "deadhop"
        assert len(service.auths) == 1
        assert auth_tags(service.auths[0])["challenge"] == next(iter(service.challenges.values()))
        assert [r for _, r in service.reqs] == [service.reqs[0][1]] * 2


async def test_auth_required_closed_after_answering_resubscribes_without_signing_again(
    service: FakeService,
) -> None:
    service.auth = True
    service.close_unauthed = "once"
    async with client(service) as d:
        assert (await d.info()).name == "deadhop"
        assert len(service.auths) == 1
        assert len(service.reqs) == 2


async def test_auth_required_closed_does_not_loop(service: FakeService) -> None:
    service.auth = True
    service.close_unauthed = "always"
    async with client(service) as d:
        with pytest.raises(ApiError) as e:
            await d.info()
        assert e.value.code == "timeout"
        assert len(service.auths) == 1
        assert len(service.reqs) == 2
