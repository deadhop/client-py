"""ContextVM (MCP over Nostr) for one caller: just enough to call tools.

A request is a JSON-RPC message in a kind 25910 event signed by the caller and
addressed to the service (a ``p`` tag). That event is encrypted with NIP-44 to
the service by a throwaway key and sent in a kind 21059 gift wrap, which relays
forward without storing. The reply comes back the same way. It is accepted only
when the event inside decrypts, carries a valid signature by the service's key,
and names the request's event id in an ``e`` tag. Anyone can publish a wrap
addressed to us, so without these checks a stranger could answer for the service.

A relay may ask for NIP-42 authentication (``["AUTH", challenge]``) before it
delivers events addressed to a key. The client answers with a kind 22242 event
signed by its own key, the one replies are addressed to, and only when asked:
relays that never send a challenge work as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

import nostr_sdk
import websockets
from websockets.asyncio.client import ClientConnection

from ._config import ServiceConfig
from ._errors import ApiError, from_rpc_error

CTXVM_KIND = 25910
"""ContextVM request and response event kind."""
GIFT_WRAP_KIND = 1059
EPHEMERAL_GIFT_WRAP_KIND = 21059
AUTH_KIND = 22242
_MAX_MESSAGE = 1024 * 1024
_SEEN_LIMIT = 4096


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _tags(event: nostr_sdk.Event | nostr_sdk.UnsignedEvent) -> list[list[str]]:
    return [t.to_vec() for t in event.tags()]


class _Relay:
    """One relay connection: publishes events and feeds what arrives to the transport."""

    def __init__(self, url: str, transport: Transport) -> None:
        self.url = url
        self._transport = transport
        self._ws: ClientConnection | None = None
        self._reader: asyncio.Task[None] | None = None
        self._acks: dict[str, asyncio.Future[tuple[bool, str]]] = {}
        # One (re)connect at a time: two would each replace the other's socket.
        self.lock = asyncio.Lock()
        # Per connection: the subscription, to send again after an auth-required
        # CLOSED, and the authentication state (reset on every connect).
        self._req = ""
        self._subscription = ""
        self._challenge: str | None = None
        self._answered: set[str] = set()
        self._closed_for_auth = False
        self._resubscribed = False

    @property
    def is_open(self) -> bool:
        return self._ws is not None and self._reader is not None and not self._reader.done()

    async def open(self, subscription: str, filters: list[dict[str, Any]], timeout: float) -> None:
        self._ws = await websockets.connect(self.url, open_timeout=timeout, max_size=2 * _MAX_MESSAGE)
        self._req = _json(["REQ", subscription, *filters])
        self._subscription = subscription
        self._challenge = None
        self._answered = set()
        self._closed_for_auth = False
        self._resubscribed = False
        await self._ws.send(self._req)
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, list) or not msg:
                    continue
                if msg[0] == "EVENT" and len(msg) >= 3:
                    self._transport._receive(msg[2])
                elif msg[0] == "OK" and len(msg) >= 4 and isinstance(msg[1], str):
                    ack = self._acks.pop(msg[1], None)
                    if ack is not None and not ack.done():
                        ack.set_result((msg[2] is True, str(msg[3])))
                elif msg[0] == "AUTH" and len(msg) >= 2 and isinstance(msg[1], str):
                    self._challenge = msg[1]
                    await self._authenticate()
                    if self._closed_for_auth:
                        await self._resubscribe()
                elif (
                    msg[0] == "CLOSED"
                    and len(msg) >= 3
                    and msg[1] == self._subscription
                    and str(msg[2]).startswith("auth-required:")
                ):
                    # Without a challenge yet, wait for one before asking again.
                    self._closed_for_auth = True
                    if self._challenge is not None:
                        await self._authenticate()
                        await self._resubscribe()
        except websockets.ConnectionClosed:
            pass
        finally:
            for ack in self._acks.values():
                if not ack.done():
                    ack.set_result((False, "connection closed"))
            self._acks.clear()

    async def _authenticate(self) -> None:
        """Answer the latest challenge, once: a relay that refuses it says so in an OK we ignore."""
        assert self._ws is not None
        challenge = self._challenge
        if challenge is None or challenge in self._answered:
            return
        self._answered.add(challenge)
        await self._ws.send(_json(["AUTH", self._transport._auth_event(self.url, challenge)]))

    async def _resubscribe(self) -> None:
        """Send the subscription again after an auth-required CLOSED, once per connection."""
        assert self._ws is not None
        self._closed_for_auth = False
        if self._resubscribed:
            return
        self._resubscribed = True
        await self._ws.send(self._req)

    async def publish(self, event_json: str, event_id: str) -> tuple[bool, str]:
        if not self.is_open:
            return False, "not connected"
        assert self._ws is not None
        ack: asyncio.Future[tuple[bool, str]] = asyncio.get_running_loop().create_future()
        self._acks[event_id] = ack
        try:
            await self._ws.send(f'["EVENT",{event_json}]')
        except websockets.ConnectionClosed:
            self._acks.pop(event_id, None)
            return False, "connection closed"
        return await ack

    async def close(self) -> None:
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(BaseException):
                await self._reader
        self._ws = None
        self._reader = None


class Transport:
    """An encrypted request/reply channel to one service over its relays."""

    def __init__(self, keys: nostr_sdk.Keys, config: ServiceConfig, *, publish_timeout: float = 10.0) -> None:
        self._keys = keys
        self._me: str = keys.public_key().to_hex()
        self._server = nostr_sdk.PublicKey.parse(config.server_pubkey)
        self._server_hex = config.server_pubkey
        self._relays = [_Relay(url, self) for url in config.relays]
        self._pending: dict[str, asyncio.Future[str]] = {}
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._next_id = 0
        self._publish_timeout = publish_timeout
        self._redial: asyncio.Task[None] | None = None

    @property
    def pubkey(self) -> str:
        """Hex public key of the signing identity."""
        return str(self._me)

    async def open(self, timeout: float) -> None:
        """Connect to every relay that answers in time. Fails if none does."""
        await self._connect_closed(timeout)
        if not any(r.is_open for r in self._relays):
            raise ApiError("network", "no relay could be reached")

    async def _connect_closed(self, timeout: float) -> None:
        # A little before now: a relay applies `since` to live events too.
        since = int(time.time()) - 60
        filters = [{"kinds": [GIFT_WRAP_KIND, EPHEMERAL_GIFT_WRAP_KIND], "#p": [self._me], "since": since}]

        async def one(relay: _Relay) -> None:
            async with relay.lock:
                if relay.is_open:
                    return
                with contextlib.suppress(Exception):
                    await relay.close()
                    await relay.open("deadhop", filters, timeout)

        await asyncio.gather(*(one(r) for r in self._relays if not r.is_open))

    async def _ensure_relays(self) -> None:
        """Reconnect closed relays. While another relay is open, do it in the
        background, so one unreachable relay does not slow every call down."""
        if all(r.is_open for r in self._relays):
            return
        if any(r.is_open for r in self._relays):
            if self._redial is None or self._redial.done():
                self._redial = asyncio.create_task(self._connect_closed(self._publish_timeout))
            return
        await self._connect_closed(self._publish_timeout)

    async def close(self) -> None:
        if self._redial is not None:
            self._redial.cancel()
            with contextlib.suppress(BaseException):
                await self._redial
        await asyncio.gather(*(r.close() for r in self._relays))
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ApiError("network", "connection closed"))
        self._pending.clear()

    # ── Incoming ─────────────────────────────────────────────────────────

    def _receive(self, raw: Any) -> None:
        """Handle an event from a relay. Anything that is not a valid reply is dropped."""
        try:
            wrap = nostr_sdk.Event.from_json(_json(raw))
        except nostr_sdk.NostrSdkError:
            return
        wrap_id = wrap.id().to_hex()
        if wrap_id in self._seen or wrap.kind().as_u16() not in (GIFT_WRAP_KIND, EPHEMERAL_GIFT_WRAP_KIND):
            return
        if not wrap.verify():
            return
        try:
            plain = nostr_sdk.nip44_decrypt(self._keys.secret_key(), wrap.author(), wrap.content())
            inner = nostr_sdk.Event.from_json(plain)
        except nostr_sdk.NostrSdkError:
            return
        # The wrap is signed by a throwaway key: the inner event is what proves who answered.
        if not inner.verify() or inner.author().to_hex() != self._server_hex or inner.kind().as_u16() != CTXVM_KIND:
            return
        self._seen[wrap_id] = None
        if len(self._seen) > _SEEN_LIMIT:
            self._seen.popitem(last=False)
        for tag in _tags(inner):
            if len(tag) >= 2 and tag[0] == "e":
                fut = self._pending.get(tag[1])
                if fut is not None and not fut.done():
                    fut.set_result(inner.content())
                return

    # ── Outgoing ─────────────────────────────────────────────────────────

    def _auth_event(self, relay_url: str, challenge: str) -> dict[str, Any]:
        """A NIP-42 answer to ``challenge``, signed by our own key: replies are addressed to it."""
        event = (
            nostr_sdk.EventBuilder(nostr_sdk.Kind(AUTH_KIND), "")
            .tags([nostr_sdk.Tag.parse(["relay", relay_url]), nostr_sdk.Tag.parse(["challenge", challenge])])
            .finalize(self._keys)
        )
        value: dict[str, Any] = json.loads(event.as_json())
        return value

    def _unsigned(self, message: dict[str, Any]) -> nostr_sdk.UnsignedEvent:
        builder = nostr_sdk.EventBuilder(nostr_sdk.Kind(CTXVM_KIND), _json(message))
        builder = builder.tags([nostr_sdk.Tag.parse(["p", self._server_hex])])
        return builder.finalize_unsigned(self._keys.public_key())

    async def _send(self, inner: nostr_sdk.Event) -> None:
        eph = nostr_sdk.Keys.generate()
        sealed = nostr_sdk.nip44_encrypt(eph.secret_key(), self._server, inner.as_json(), nostr_sdk.Nip44Version.V2)
        wrap = (
            nostr_sdk.EventBuilder(nostr_sdk.Kind(EPHEMERAL_GIFT_WRAP_KIND), sealed)
            .tags([nostr_sdk.Tag.parse(["p", self._server_hex])])
            .finalize(eph)
        )
        await self._ensure_relays()
        open_relays = [r for r in self._relays if r.is_open]
        if not open_relays:
            raise ApiError("network", "no relay could be reached")
        wrap_json, wrap_id = wrap.as_json(), wrap.id().to_hex()
        # Done as soon as one relay accepts it.
        tasks = [asyncio.create_task(r.publish(wrap_json, wrap_id)) for r in open_relays]
        refusals: list[str] = []
        try:
            for next_done in asyncio.as_completed(tasks, timeout=self._publish_timeout):
                ok, why = await next_done
                if ok:
                    return
                refusals.append(why)
        except TimeoutError:
            raise ApiError("network", "no relay accepted the request") from None
        finally:
            for t in tasks:
                t.cancel()
        raise ApiError("network", "; ".join(refusals)[:300] or "no relay accepted the request")

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Send a JSON-RPC notification (no reply)."""
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        await self._send(self._unsigned(message).sign(self._keys))

    async def request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float,
        mine: Callable[[nostr_sdk.UnsignedEvent], Awaitable[nostr_sdk.UnsignedEvent]] | None = None,
    ) -> Any:
        """Send a JSON-RPC request and return its ``result``.

        ``mine`` turns the unsigned request event into one carrying proof of work.
        """
        self._next_id += 1
        unsigned = self._unsigned({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params})
        if mine is not None:
            unsigned = await mine(unsigned)
        inner = unsigned.sign(self._keys)
        request_id = inner.id().to_hex()
        reply: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = reply
        try:
            await self._send(inner)
            content = await asyncio.wait_for(reply, timeout)
        except TimeoutError:
            raise ApiError("timeout") from None
        finally:
            self._pending.pop(request_id, None)
        try:
            message = json.loads(content)
        except ValueError:
            raise ApiError("bad_response") from None
        if not isinstance(message, dict):
            raise ApiError("bad_response")
        if "error" in message:
            raise from_rpc_error(message["error"])
        if "result" not in message:
            raise ApiError("bad_response")
        return message["result"]
