<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://deadhop.run/docs/mark-fog.svg">
  <img alt="deadhop mark" src="https://deadhop.run/docs/mark.svg" width="72">
</picture>

# deadhop-client for Python

Create bitcoin invoices on a [deadhop](https://deadhop.run) service and check that they are paid,
from your Python backend.

[![CI](https://img.shields.io/github/actions/workflow/status/deadhop/client-py/ci.yml?branch=main&style=for-the-badge&label=ci)](https://github.com/deadhop/client-py/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-5fc6b9?style=for-the-badge)](pyproject.toml)
[![License](https://img.shields.io/github/license/deadhop/client-py?style=for-the-badge)](LICENSE)

</div>

> **Beta.** deadhop and this client are beta software, and there could be bugs. They have only been tested with
> small amounts: start small, with sums you can afford to lose. Known problems are in the
> [open issues](https://github.com/deadhop/client-py/issues); please report anything else you find.

A deadhop service has no web address. Your code reaches it through Nostr relays, with nothing
but the service's public key and a relay it listens on. This package handles that connection,
the proof of work a public invoice needs, and checking every answer before you see it. It is
the Python sibling of [`@deadhop/client`](https://github.com/deadhop/js/tree/main/packages/client)
and has no UI. Show the invoice with the JavaScript components, or on your own page.

```sh
pip install "git+https://github.com/deadhop/client-py@main"
```

The package is not on PyPI yet. Until the first release (`pip install deadhop-client`), install
it from this repository.

Python 3.11 or later, on Linux, macOS and Windows. The Nostr cryptography comes from
[`nostr-sdk`](https://pypi.org/project/nostr-sdk/) (prebuilt wheels, no compiler needed).

## Create an invoice and check it is paid

```python
import asyncio, os
from deadhop_client import Deadhop

deadhop = Deadhop(
    server_pubkey=os.environ["DEADHOP_SERVER_PUBKEY"],  # hex, npub or nprofile
    relays=os.environ["DEADHOP_RELAYS"].split(","),
    secret_key=os.environ["DEADHOP_BACKEND_NSEC"],  # an operator key: no proof of work
)


async def main() -> None:
    invoice = await deadhop.create_invoice(21_000, memo="Order 42")
    print(invoice.bip21)  # bitcoin:bcrt1q…?amount=0.00021000

    # …later, before you ship:
    paid = await deadhop.get_invoice(invoice.id)
    if paid.status == "confirmed" and paid.amount_sat == 21_000:
        print("ship it")
    await deadhop.close()


asyncio.run(main())
```

Create one `Deadhop` per process. It connects on first use, keeps one connection, and tries
again on the next call after a failure. It is also an async context manager.

### Who signs

Leave out `secret_key` and each `Deadhop` makes a throwaway key, which makes it a guest. A guest
can create invoices only if the service allows public invoicing, and it first mines the work the
service asks for (about 0.6 s on one core of a laptop at the service's default of 20 bits). Pass
an `nsec` (or hex) whose public key is in the service's operators (`DEADHOP_ADMINS`) to skip the
work. An operator key can also manage the service, so keep it in your server's secrets. See
[Give your backend a key](https://deadhop.run/docs/integrate-backend.html#give-your-backend-a-key).

## Check before you fulfil

`detected` means the payment has been seen. It is not final yet, and an unconfirmed payment can
still disappear, so wait for `confirmed`. An `expired` invoice can still become `confirmed`,
because the service keeps watching for late payments. When someone else created the invoice,
check the amount too.

There are no webhooks. Poll `get_invoice`, or wait in a background task:

```python
invoice = await deadhop.wait_for_invoice(invoice_id, until=("confirmed",), interval=10, timeout=3600)
```

## Errors

Every failure is an `ApiError` with a stable `code`, and a message fit to show to people:

```python
from deadhop_client import ApiError

try:
    await deadhop.create_invoice(500)
except ApiError as e:
    if e.code == "invalid_params":
        print(e.message)  # The service rejected the request as invalid. (amount_sat must be between …)
```

| Code | Meaning |
| --- | --- |
| `unauthorized` | This key may not do that (is it in `DEADHOP_ADMINS`?) |
| `invalid_params` | The request was refused as invalid (amount out of range, bad id) |
| `not_found` | No such invoice |
| `rate_limited`, `capacity`, `paused` | Try again later, or the operator stopped invoicing. A `capacity` error may carry a spam check (`e.challenge`): see below |
| `pow_rejected`, `pow_failed` | The proof of work was refused (check the clock), or the service asks for more than `max_pow_bits` |
| `timeout`, `network` | The service did not answer on these relays |
| `bad_response` | The answer failed validation and was discarded |
| `internal` | The service had an internal error |

## Spam checks

While a service sees invoice spam, it asks keys without a recent pass to pass a check before
`create_invoice` goes through. The call then fails with `capacity` and a `challenge`. A check has
two routes, and the service may offer either or both.

The work route needs no person. The client finds a nonce that gives SHA-256 of the challenge's
token and the nonce `challenge.work_bits` leading zero bits (16 to 28). The puzzle route is a
small picture for a person to read (`challenge.puzzle`), with a little work on top. The person
types the characters, turns the picture upright, picks the odd tiles or counts the shapes.

`create_invoice` handles this for you. With no hook, it does the work route itself when the
service offers it and asks for at most `max_pow_bits` (a fraction of a second at 20 bits on
one core of a laptop, a minute or two at 28; it runs in a thread and stops when the call is
cancelled), then sends the request again. A passed check lets the key create invoices for a while (`pass_secs`,
`pass_invoices`). Pass `on_challenge` to decide yourself, for example to show a puzzle to the
person paying:

```python
from deadhop_client import Challenge, ChallengeAnswer, normalise_answer, solve_work


async def answer(check: Challenge) -> ChallengeAnswer | None:
    if check.puzzle is None:
        return None  # give up: create_invoice raises ApiError("capacity") with e.challenge
    raw = await ask_the_person(check.puzzle)  # yours: draw check.puzzle.image.levels()
    nonce = await solve_work(check.token, check.puzzle.work_bits)
    return ChallengeAnswer(check.token, nonce, normalise_answer(check.puzzle.kind, raw))


invoice = await deadhop.create_invoice(21_000, on_challenge=answer)  # or Deadhop(..., on_challenge=answer)
```

The hook gets every check and is the only route when set. It returns the answer, or `None` to
give up. `create_invoice` answers at most twice per call (a wrong or late answer brings a new
check, `challenge.retry`); after that, or when it cannot answer, it raises the `capacity`
error with `e.challenge` set. A check that is not exactly the expected format is ignored, and
the error is a plain `capacity`. An operator key is never checked.

`await deadhop.info()` returns the service's limits (`min_amount_sat`, `max_amount_sat`,
`max_expiry_secs`, …) and how much proof of work it asks of your key.

## API

| Name | What it is |
| --- | --- |
| `Deadhop(server_pubkey, relays, *, secret_key=None, connect_timeout=20, call_timeout=60, max_pow_bits=28, on_challenge=None)` | One service. Raises `ValueError` for an unusable key or relay list |
| `info()` | `ServiceInfo`: name, network, limits, `pow_bits`, `is_admin` |
| `create_invoice(amount_sat, memo=None, expiry_secs=None, *, on_challenge=None)` | A new `Invoice`, after any spam check |
| `get_invoice(invoice_id)` | The invoice now. Any key can read any invoice: the id is the capability |
| `wait_for_invoice(invoice_id, until=("confirmed", "expired"), *, interval=5, timeout=None)` | Polls until the status is in `until` |
| `call_tool(name, arguments)` | Any other tool, such as the operator tools, unvalidated |
| `close()` | Closes the relay connections; the next call opens them again |
| `Invoice`, `ServiceInfo` | Frozen dataclasses of what the service reported |
| `ApiError`, `ERROR_CODES` | Every failure, with its `code` (and `challenge`, for a spam check) |
| `Challenge`, `Puzzle`, `Bitmap`, `ChallengeAnswer`, `OnChallenge` | A spam check, its puzzle and pictures, and the answer a hook returns |
| `solve_work(token, bits, *, deadline=None)` | The work of a check: the nonce, as lowercase hex. Stops when cancelled or at `deadline` (a `time.monotonic()` value) |
| `normalise_answer(kind, raw)`, `parse_challenge`, `challenge_work_bits` | A puzzle answer as the service compares it; the checks behind the client |
| `parse_invoice`, `parse_info`, `parse_config`, `normalize_pubkey`, `uri_matches` | The checks behind the client, for your own use |

## What is checked

The client refuses an answer before you see it when it is not the service's or not what you
asked for.

It checks who answered. Anyone can publish an event to your key on a relay. Replies arrive
encrypted (NIP-44) in a gift wrap signed by a throwaway key, so the wrap proves nothing. The
client reads a reply only when the event inside is signed by the service's key and names your
request, and it ignores everything else.

It limits who may read the replies. When a relay asks for NIP-42 authentication, the client signs
the relay's challenge with its own key, the one replies are addressed to. A relay that delivers
replies only to their recipient, like deadhop's own, can then send them to you and to no one
else. Relays that do not ask work as before.

It checks what the answer says. Invoices, service info and spam checks must have exactly the
expected fields, in range. The `bip21` URI must pay exactly the invoice's address and amount, and
an answer must be about the invoice id or amount you asked for.

The JavaScript client follows the same rules, and both are tested against one set of cases
(`tests/vectors.json`, generated from `@deadhop/client`).

## Develop

You need Python 3.11+ and [`just`](https://github.com/casey/just).

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e . --group dev       # pip 25.1 or later
just check      # ruff, mypy --strict, unit tests (an in-process relay and service)
just package    # build, twine check, install the wheel in a fresh venv
just e2e        # against a running service: see below
```

The end-to-end tests create, pay and confirm a real regtest invoice. They need the regtest stack
from [deadhop/stack](https://github.com/deadhop/stack) (`just up`, `just server` there), then:

```sh
export DEADHOP_E2E_SERVER=<the service's hex key> DEADHOP_E2E_RELAY=ws://127.0.0.1:7777
export DEADHOP_E2E_PAY=<path to deadhop/stack>/scripts/dev-pay.sh       # optional: pays and confirms
export DEADHOP_E2E_OPERATOR_NSEC=<an operator nsec>                     # optional: the operator path
just e2e
```

```
.
├── .github/workflows/    ci.yml (every push and pull request), publish.yml (tags)
├── scripts/              check-wheel.sh
├── src/deadhop_client/   the package
├── tests/                unit tests, the shared vectors, the e2e test
├── justfile
├── pyproject.toml
└── RELEASING.md          versions, tags, and the PyPI setup
```

Releases go to PyPI from a `vX.Y.Z` tag, with trusted publishing. [RELEASING.md](RELEASING.md)
has the steps.

## Contributing

Issues and pull requests are welcome here. CI runs `just check` and the package check on every
pull request. Doc changes go to [deadhop/site](https://github.com/deadhop/site).

## License

[MIT](LICENSE).
