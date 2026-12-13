# Releasing deadhop-client (Python)

Releases go to [PyPI](https://pypi.org/project/deadhop-client/) from a tag, through
`.github/workflows/publish.yml`. The repository holds no PyPI token. PyPI trusts the workflow
itself (trusted publishing, OIDC).

## One-time setup (before the first release)

The name `deadhop-client` is free on PyPI today. Nothing reserves it until the first upload, so
set this up and release soon.

First, you need a PyPI account with two-factor authentication, owned by (or shared with) the
deadhop maintainers. If deadhop has a PyPI organization, add the pending publisher below from the
organization so it owns the project.

Second, add a pending trusted publisher. On PyPI, open *Your account → Publishing → Add a new
pending publisher → GitHub* and fill in:

| Field | Value |
| --- | --- |
| PyPI project name | `deadhop-client` |
| Owner | `deadhop` |
| Repository name | `client-py` |
| Workflow name | `publish.yml` |
| Environment name | `pypi` |

A pending publisher does not reserve the name. It turns into the project's normal trusted
publisher on the first successful upload.

Third, create the `pypi` environment on GitHub, in *deadhop/client-py → Settings → Environments →
New environment → `pypi`*. Under *Deployment branches and tags*, allow only tags matching `v*`.
Add required reviewers if releases should wait for a person's approval.

No secrets are needed. The `pypi` job gets a short-lived token from PyPI through
`id-token: write`.

## Each release

Set the version in both places, `version` in `pyproject.toml` and `__version__` in
`src/deadhop_client/_client.py`. If the JavaScript client's rules changed, update the shared
vectors (`tests/vectors.json`) first.

Run `just check && just package`, and the end-to-end tests against the regtest stack (README,
*Develop*). Commit, push to `main` and wait for CI. Then tag and push with
`git tag vX.Y.Z && git push origin vX.Y.Z`.

The workflow checks that the tag matches both version strings, runs the checks, builds the
sdist and wheel, installs the wheel in a fresh venv, then uploads to PyPI. A version already on
PyPI cannot be uploaded again, so bump the version to retry a release that got as far as PyPI.

After the first release, change the README's install line to `pip install deadhop-client`, and
add the PyPI badge:

```md
[![PyPI](https://img.shields.io/pypi/v/deadhop-client?style=for-the-badge)](https://pypi.org/project/deadhop-client/)
```
