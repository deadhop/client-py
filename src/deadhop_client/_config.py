"""Where to reach a service, and who signs: parsed and checked up front."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import nostr_sdk

_HEX64 = re.compile(r"[0-9a-f]{64}")
_RELAY = re.compile(r"wss?://\S+")


@dataclass(frozen=True, slots=True)
class ServiceConfig:
    """Where to reach a deadhop service: its public key and the relays it listens on."""

    server_pubkey: str
    """Lowercase hex public key."""
    relays: tuple[str, ...]
    """``wss://`` (or ``ws://``) relays shared with the service, 1 to 8."""


def normalize_pubkey(value: str) -> str | None:
    """Accept a hex key, ``npub`` or ``nprofile`` (with or without ``nostr:``); return lowercase hex."""
    v = value.strip()
    if v.startswith("nostr:"):
        v = v[len("nostr:") :]
    if _HEX64.fullmatch(v.lower()):
        return v.lower()
    try:
        if v.startswith("npub1"):
            return str(nostr_sdk.PublicKey.parse(v).to_hex())
        if v.startswith("nprofile1"):
            return str(nostr_sdk.Nip19Profile.from_bech32(v).public_key().to_hex())
    except nostr_sdk.NostrSdkError:
        return None
    return None


def parse_config(server_pubkey: str, relays: Sequence[str]) -> ServiceConfig:
    """Validate where to reach the service. Raises ``ValueError`` if it is unusable."""
    hex_key = normalize_pubkey(server_pubkey) if isinstance(server_pubkey, str) else None
    relay_list = tuple(relays) if not isinstance(relays, str) else ()
    if (
        hex_key is None
        or not 1 <= len(relay_list) <= 8
        or not all(isinstance(r, str) and _RELAY.fullmatch(r) for r in relay_list)
    ):
        raise ValueError(
            'Invalid deadhop service config: it needs "server_pubkey" (hex or npub) '
            'and "relays" (ws:// or wss:// URLs).'
        )
    return ServiceConfig(hex_key, relay_list)


def parse_secret(value: str) -> nostr_sdk.Keys:
    """Parse an ``nsec`` or 64-character hex secret key."""
    v = value.strip()
    if re.fullmatch(r"[0-9a-fA-F]{64}", v) or v.startswith("nsec1"):
        try:
            return nostr_sdk.Keys(nostr_sdk.SecretKey.parse(v.lower() if not v.startswith("nsec1") else v))
        except nostr_sdk.NostrSdkError:
            pass
    raise ValueError("Enter an nsec or a 64-character hex secret key")
