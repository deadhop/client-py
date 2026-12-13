# deadhop-client (Python). `just check` is what CI runs.

default:
    @just --list

# Lint, format check, strict types, unit tests
check:
    ruff check .
    ruff format --check .
    mypy src
    pytest -q

# Unit tests only
test:
    pytest -q

# Build the sdist and wheel, check their metadata, and install the wheel in a fresh venv
package:
    #!/usr/bin/env bash
    set -euo pipefail
    out="$(mktemp -d)"
    python -m build --outdir "$out"
    twine check --strict "$out"/*
    scripts/check-wheel.sh "$out"

# End to end against a running service (see tests/test_e2e.py for the variables)
e2e:
    pytest -q -m e2e tests/test_e2e.py -rs

# The prose gate CI runs (needs qc: cargo install --locked --git https://github.com/deadhop/qc --tag v0.1.0)
prose:
    qc prose
