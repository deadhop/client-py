"""A relay and a deadhop service in one process, for the transport tests.

The relay is a real websocket server speaking NIP-01. The service unwraps each
request like the real one does and answers with whatever the test asks for.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import nostr_sdk
from websockets.asyncio.server import ServerConnection, serve

from deadhop_client._pow import leading_zero_bits

ADDRESS = "bcrt1qw508d6qejxtdg4y5r3zarvary0c5xw7kygt080"


def invoice(**over: Any) -> dict[str, Any]:
    base = {
        "id": "0123456789abcdef0123456789abcdef",
        "address": ADDRESS,
        "amount_sat": 50000,
        "memo": "table 4",
        "status": "pending",
        "received_sat": 0,
        "confirmed_sat": 0,
        "created_at": 1700000000,
        "expires_at": 1700003600,
        "settled_at": None,
        "bip21": f"bitcoin:{ADDRESS}?amount=0.00050000",
        "confirmations_required": 1,
    }
    return {**base, **over}


def info(**over: Any) -> dict[str, Any]:
    base = {
        "name": "deadhop",
        "version": "0.1.0",
        "network": "regtest",
        "public_invoicing": True,
        "pow_bits": 8,
        "pow_window_secs": 600,
        "min_confirmations": 1,
        "default_expiry_secs": 3600,
        "max_expiry_secs": 86400,
        "min_amount_sat": 1000,
        "max_amount_sat": 100000000,
        "is_admin": False,
    }
    return {**base, **over}


def tool_result(content: Any) -> dict[str, Any]:
    return {"content": [], "structuredContent": content, "isError": False}


Reply = Callable[[dict[str, Any], nostr_sdk.Event], "dict[str, Any] | None"]


class FakeService:
    """Answers requests addressed to ``keys``. ``reply`` decides each answer."""

    def __init__(self) -> None:
        self.keys = nostr_sdk.Keys.generate()
        self.pubkey = self.keys.public_key().to_hex()
        self.requests: list[tuple[dict[str, Any], nostr_sdk.Event]] = []
        self.clients: set[ServerConnection] = set()
        self.connections = 0
        self.subs: dict[ServerConnection, tuple[str, dict[str, Any]]] = {}
        self.refuse: str | None = None
        self.answer_with: Callable[[dict[str, Any], nostr_sdk.Event], list[str]] | None = None
        self.tools: dict[str, Any] = {"get_info": tool_result(info()), "create_invoice": tool_result(invoice())}

    async def __aenter__(self) -> FakeService:
        self._server = await serve(self._handle, "127.0.0.1", 0)
        port = next(iter(self._server.sockets)).getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *_: object) -> None:
        self._server.close()
        await self._server.wait_closed()

    # The relay ─────────────────────────────────────────────────────────

    async def _handle(self, ws: ServerConnection) -> None:
        self.clients.add(ws)
        self.connections += 1
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg[0] == "REQ":
                    self.subs[ws] = (msg[1], msg[2])
                    await ws.send(json.dumps(["EOSE", msg[1]]))
                elif msg[0] == "EVENT":
                    ev = msg[1]
                    if self.refuse is not None:
                        await ws.send(json.dumps(["OK", ev["id"], False, self.refuse]))
                        continue
                    await ws.send(json.dumps(["OK", ev["id"], True, ""]))
                    await self._serve(ev)
        finally:
            self.clients.discard(ws)
            self.subs.pop(ws, None)

    async def broadcast(self, event_json: str) -> None:
        ev = json.loads(event_json)
        for ws, (sub, flt) in list(self.subs.items()):
            p = [t[1] for t in ev["tags"] if t[0] == "p"]
            if ev["kind"] in flt.get("kinds", []) and any(x in flt.get("#p", []) for x in p):
                await ws.send(json.dumps(["EVENT", sub, ev]))

    # The service ───────────────────────────────────────────────────────

    async def _serve(self, wrap_raw: dict[str, Any]) -> None:
        wrap = nostr_sdk.Event.from_json(json.dumps(wrap_raw))
        assert wrap.verify()
        assert wrap.kind().as_u16() == 21059
        inner = nostr_sdk.Event.from_json(
            nostr_sdk.nip44_decrypt(self.keys.secret_key(), wrap.author(), wrap.content())
        )
        assert inner.verify()
        assert inner.kind().as_u16() == 25910
        assert ["p", self.pubkey] in [t.to_vec() for t in inner.tags()]
        message = json.loads(inner.content())
        self.requests.append((message, inner))
        if "id" not in message:
            return
        if self.answer_with is not None:
            for ev in self.answer_with(message, inner):
                await self.broadcast(ev)
            return
        await self.broadcast(self.reply_event(inner, self.result_for(message)))

    def result_for(self, message: dict[str, Any]) -> dict[str, Any]:
        if message["method"] == "initialize":
            body: Any = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "0"},
            }
        else:
            body = self.tools[message["params"]["name"]]
            if callable(body):
                body = body(message, None)
        if isinstance(body, dict) and "__error__" in body:
            return {"jsonrpc": "2.0", "id": message["id"], "error": body["__error__"]}
        return {"jsonrpc": "2.0", "id": message["id"], "result": body}

    def reply_event(
        self,
        request: nostr_sdk.Event,
        message: dict[str, Any],
        *,
        signer: nostr_sdk.Keys | None = None,
        e_tag: str | None = None,
        kind: int = 21059,
    ) -> str:
        signer = signer or self.keys
        client = request.author()
        inner = (
            nostr_sdk.EventBuilder(nostr_sdk.Kind(25910), json.dumps(message))
            .tags(
                [
                    nostr_sdk.Tag.parse(["p", client.to_hex()]),
                    nostr_sdk.Tag.parse(["e", e_tag or request.id().to_hex()]),
                ]
            )
            .finalize(signer)
        )
        eph = nostr_sdk.Keys.generate()
        sealed = nostr_sdk.nip44_encrypt(eph.secret_key(), client, inner.as_json(), nostr_sdk.Nip44Version.V2)
        return (
            nostr_sdk.EventBuilder(nostr_sdk.Kind(kind), sealed)
            .tags([nostr_sdk.Tag.parse(["p", client.to_hex()])])
            .finalize(eph)
            .as_json()
        )

    def work_of(self, event: nostr_sdk.Event) -> int:
        return leading_zero_bits(event.id().to_hex())


async def settle() -> None:
    await asyncio.sleep(0.05)
