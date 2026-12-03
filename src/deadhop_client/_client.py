"""The client: one lazily opened connection to one deadhop service."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Collection, Sequence
from typing import Any

import nostr_sdk

from ._challenge import Challenge, ChallengeAnswer
from ._config import ServiceConfig, parse_config, parse_secret
from ._errors import ApiError
from ._models import Invoice, InvoiceStatus, ServiceInfo, parse_info, parse_invoice
from ._pow import MAX_POW_BITS, PowError, mine, solve_work
from ._transport import Transport

__version__ = "0.2.0"

OnChallenge = Callable[[Challenge], Awaitable[ChallengeAnswer | None]]
"""Answers a spam check: returns the answer to send, or ``None`` to give up (``ApiError('capacity')``)."""

MAX_CHALLENGE_RETRIES = 2
"""Answers ``create_invoice`` sends per call, a check after an answer included."""

CONNECT_TIMEOUT = 20.0
"""Seconds connecting waits for the service to answer before giving up."""
CALL_TIMEOUT = 60.0
"""Seconds a call waits for its answer."""
PROTOCOL_VERSION = "2025-03-26"


class _Session:
    def __init__(self, transport: Transport, info: ServiceInfo) -> None:
        self.transport = transport
        self.info = info


class Deadhop:
    """A deadhop service. Connects on first use; share one instance per process.

    Use it as an async context manager, or call :meth:`close` when done::

        async with Deadhop(server_pubkey="npub1…", relays=["wss://relay.example.com"]) as deadhop:
            invoice = await deadhop.create_invoice(amount_sat=5000, memo="Order 42")
    """

    def __init__(
        self,
        server_pubkey: str,
        relays: Sequence[str],
        *,
        secret_key: str | None = None,
        connect_timeout: float = CONNECT_TIMEOUT,
        call_timeout: float = CALL_TIMEOUT,
        max_pow_bits: int = MAX_POW_BITS,
        on_challenge: OnChallenge | None = None,
        client_name: str = "deadhop-client-py",
    ) -> None:
        """
        :param server_pubkey: The service's public key: hex, ``npub`` or ``nprofile``.
        :param relays: 1 to 8 ``wss://`` (or ``ws://``) relays the service listens on.
        :param secret_key: Who signs requests, as an ``nsec`` or hex. Leave it out for a
            throwaway key (a guest, who must do proof of work to create invoices). An
            operator key creates invoices without proof of work.
        :param max_pow_bits: Most proof of work done for a request or a spam check.
        :param on_challenge: Answers spam checks (see :meth:`create_invoice`). Without it, the
            client does the work of a check itself when it allows that.
        :raises ValueError: if the config or the secret key is unusable.
        """
        self.config: ServiceConfig = parse_config(server_pubkey, relays)
        self._keys = nostr_sdk.Keys.generate() if secret_key is None else parse_secret(secret_key)
        try:
            # A hex key that is not a point on the curve: nothing can be encrypted to it.
            nostr_sdk.nip44_encrypt(
                self._keys.secret_key(),
                nostr_sdk.PublicKey.parse(self.config.server_pubkey),
                "x",
                nostr_sdk.Nip44Version.V2,
            )
        except nostr_sdk.NostrSdkError:
            raise ValueError("Invalid deadhop service config: the server key is not a valid public key.") from None
        self._connect_timeout = connect_timeout
        self._call_timeout = call_timeout
        self._max_pow_bits = max_pow_bits
        self._on_challenge = on_challenge
        self._client_name = client_name
        self._session: asyncio.Task[_Session] | None = None

    @property
    def pubkey(self) -> str:
        """Hex public key requests are signed with."""
        return str(self._keys.public_key().to_hex())

    async def __aenter__(self) -> Deadhop:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _open(self) -> _Session:
        transport = Transport(self._keys, self.config)
        try:
            async with asyncio.timeout(self._connect_timeout):
                # Half the budget for the relays, so an unreachable relay is reported
                # as a network error rather than the service's silence.
                await transport.open(min(10.0, self._connect_timeout / 2))
                await transport.request(
                    "initialize",
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": self._client_name, "version": __version__},
                    },
                    timeout=self._connect_timeout,
                )
                await transport.notify("notifications/initialized")
                info = parse_info(await self._tool(transport, "get_info", {}, self._connect_timeout))
        except TimeoutError:
            await transport.close()
            raise ApiError("timeout") from None
        except BaseException:
            await transport.close()
            raise
        return _Session(transport, info)

    async def _current(self) -> _Session:
        if self._session is None:
            self._session = asyncio.ensure_future(self._open())
            self._session.add_done_callback(self._forget_failure)
        return await asyncio.shield(self._session)

    def _forget_failure(self, task: asyncio.Task[_Session]) -> None:
        # A failed attempt is not remembered, even when its caller stopped
        # waiting: the next call tries again.
        if self._session is task and (task.cancelled() or task.exception() is not None):
            self._session = None

    async def _tool(self, transport: Transport, name: str, args: dict[str, Any], timeout: float, bits: int = 0) -> Any:
        async def with_work(ev: nostr_sdk.UnsignedEvent) -> nostr_sdk.UnsignedEvent:
            try:
                return await mine(ev, bits, self._max_pow_bits)
            except PowError as e:
                raise ApiError("pow_failed", str(e)) from None

        result = await transport.request(
            "tools/call",
            {"name": name, "arguments": args},
            timeout=timeout,
            mine=with_work if bits > 0 else None,
        )
        if not isinstance(result, dict):
            raise ApiError("bad_response")
        # Schema violations come back as a tool-level error result.
        if result.get("isError") is True:
            raise ApiError("invalid_params")
        return result.get("structuredContent")

    async def info(self) -> ServiceInfo:
        """The service's name, network, limits and the proof of work it asks of this key."""
        return (await self._current()).info

    async def create_invoice(
        self,
        amount_sat: int,
        memo: str | None = None,
        expiry_secs: int | None = None,
        *,
        on_challenge: OnChallenge | None = None,
    ) -> Invoice:
        """Create an invoice. A guest key mines the proof of work the service asks for first.

        While the service sees spam it may answer with a check (``ApiError('capacity')``
        with a ``challenge``). ``on_challenge`` (this call's, else the client's) is then
        given the check and returns the answer to send, or ``None`` to give up. Without
        one, the client does the check's work itself when the service offers that route
        and asks for at most ``max_pow_bits``. Either way the request is sent again with
        the answer, at most ``MAX_CHALLENGE_RETRIES`` times; when it cannot be answered,
        the ``capacity`` error is raised with its ``challenge``.

        :param amount_sat: Amount in satoshis.
        :param memo: Shown to whoever pays; up to 200 characters.
        :param expiry_secs: Lifetime in seconds (default and maximum are set by the service).
        :param on_challenge: Answers spam checks for this call.
        """
        session = await self._current()
        args: dict[str, Any] = {"amount_sat": amount_sat}
        if memo is not None:
            args["memo"] = memo
        if expiry_secs is not None:
            args["expiry_secs"] = expiry_secs
        # Operators are exempt from proof of work.
        bits = 0 if session.info.is_admin else session.info.pow_bits
        hook = on_challenge or self._on_challenge
        sent = dict(args)
        for attempt in range(MAX_CHALLENGE_RETRIES + 1):
            try:
                result = await self._tool(session.transport, "create_invoice", sent, self._call_timeout, bits)
                break
            except ApiError as e:
                if e.challenge is None or attempt == MAX_CHALLENGE_RETRIES:
                    raise
                error, challenge = e, e.challenge
            answer = await self._answer(challenge, hook)
            if answer is None:
                raise error
            # A fresh request (and proof of work) with the answer.
            sent = {**args, "challenge": answer.to_json()}
        invoice = parse_invoice(result)
        # Never report an answer about another amount as this invoice.
        if invoice.amount_sat != amount_sat:
            raise ApiError("bad_response")
        return invoice

    async def _answer(self, challenge: Challenge, hook: OnChallenge | None) -> ChallengeAnswer | None:
        if hook is not None:
            return await hook(challenge)
        if challenge.work_bits is None or challenge.work_bits > self._max_pow_bits:
            return None
        return ChallengeAnswer(challenge.token, await solve_work(challenge.token, challenge.work_bits))

    async def get_invoice(self, invoice_id: str) -> Invoice:
        """Look an invoice up by id. Works for any key: the id is the capability."""
        session = await self._current()
        invoice = parse_invoice(
            await self._tool(session.transport, "get_invoice", {"id": invoice_id}, self._call_timeout)
        )
        if invoice.id != invoice_id:
            raise ApiError("bad_response")
        return invoice

    async def wait_for_invoice(
        self,
        invoice_id: str,
        until: Collection[InvoiceStatus] = ("confirmed", "expired"),
        *,
        interval: float = 5.0,
        timeout: float | None = None,
    ) -> Invoice:
        """Poll an invoice every ``interval`` seconds until its status is one of ``until``.

        By default it returns on ``confirmed`` or ``expired``. An expired invoice can
        still become ``confirmed``: the service keeps watching it for late payments.
        Raises ``ApiError('timeout')`` after ``timeout`` seconds.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            invoice = await self.get_invoice(invoice_id)
            if invoice.status in until:
                return invoice
            if deadline is not None and time.monotonic() + interval > deadline:
                raise ApiError("timeout")
            await asyncio.sleep(interval)

    async def call_tool(self, name: str, arguments: dict[str, Any], *, timeout: float | None = None) -> Any:
        """Call any tool and return its ``structuredContent`` unvalidated (for operator tools)."""
        session = await self._current()
        return await self._tool(session.transport, name, arguments, timeout or self._call_timeout)

    async def close(self) -> None:
        """Close the relay connections. The next call opens them again."""
        task, self._session = self._session, None
        if task is None:
            return
        try:
            session = await task
        except BaseException:
            return
        await session.transport.close()
