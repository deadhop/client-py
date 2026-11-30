#!/usr/bin/env bash
# Install the built wheel into a fresh virtual environment, away from the source
# tree, and import it: proves the package works as users will get it.
set -euo pipefail
# Usage: check-wheel.sh [dist directory] (default: dist)
dir="$(cd "${1:-dist}" && pwd)"
wheel="$(ls "$dir"/*.whl)"
tmp="$(mktemp -d)"
python -m venv "$tmp/venv"
"$tmp/venv/bin/pip" install -q "$wheel"
cd "$tmp"
"$tmp/venv/bin/python" -I - <<'PY'
import deadhop_client as d
assert d.__version__
d.Deadhop("79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798", ["wss://relay.example.com"])
inv = d.parse_invoice({"id": "0" * 32, "address": "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4", "amount_sat": 1000,
    "memo": "", "status": "pending", "received_sat": 0, "confirmed_sat": 0, "created_at": 1, "expires_at": 2,
    "settled_at": None, "bip21": "bitcoin:bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4?amount=0.00001000",
    "confirmations_required": 1})
print("wheel ok:", d.__version__, inv.status)
PY
