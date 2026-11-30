"""End to end against a running deadhop service on regtest.

Skipped unless DEADHOP_E2E_SERVER (the service's key) and DEADHOP_E2E_RELAY are
set. With DEADHOP_E2E_PAY (a command run as `<cmd> <address> <sats> 1`, such as
deadhop/stack's scripts/dev-pay.sh) it also pays an invoice and waits for it to
confirm. DEADHOP_E2E_OPERATOR_NSEC adds an operator, who mines no work.
"""

import asyncio
import os
import shlex

import pytest

from deadhop_client import Deadhop

SERVER = os.environ.get("DEADHOP_E2E_SERVER")
RELAY = os.environ.get("DEADHOP_E2E_RELAY")
PAY = os.environ.get("DEADHOP_E2E_PAY")
OPERATOR = os.environ.get("DEADHOP_E2E_OPERATOR_NSEC")

pytestmark = [pytest.mark.e2e, pytest.mark.skipif(not (SERVER and RELAY), reason="no deadhop service configured")]


async def test_guest_creates_pays_and_sees_it_confirmed() -> None:
    assert SERVER and RELAY
    async with Deadhop(SERVER, [RELAY]) as d:
        info = await d.info()
        assert not info.is_admin
        inv = await d.create_invoice(21_000, memo="e2e: python 🐍")
        assert inv.status == "pending" and inv.memo == "e2e: python 🐍"
        assert (await d.get_invoice(inv.id)).id == inv.id
        if not PAY:
            pytest.skip("DEADHOP_E2E_PAY not set: created, not paid")
        proc = await asyncio.create_subprocess_exec(*shlex.split(PAY), inv.address, "21000", "1")
        assert await proc.wait() == 0
        done = await d.wait_for_invoice(inv.id, interval=1, timeout=120)
        assert done.status == "confirmed"
        assert done.confirmed_sat == 21_000


@pytest.mark.skipif(not OPERATOR, reason="DEADHOP_E2E_OPERATOR_NSEC not set")
async def test_operator_creates_without_work() -> None:
    assert SERVER and RELAY and OPERATOR
    async with Deadhop(SERVER, [RELAY], secret_key=OPERATOR) as d:
        assert (await d.info()).is_admin
        inv = await d.create_invoice(5_000)
        assert inv.amount_sat == 5_000
