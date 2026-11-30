# Releasing deadhop-client (Python)

Releases go to [PyPI](https://pypi.org/project/deadhop-client/) from a tag, through
`.github/workflows/publish.yml`. The repository holds no PyPI token: PyPI trusts the workflow
itself (trusted publishing, OIDC).

## One-time setup (before the first release)

The name `deadhop-client` is free on PyPI today. Nothing reserves it until the first upload, so
set this up and release soon.

1. **A PyPI account** with two-factor authentication, owned by (or shared with) the deadhop
   maintainers. If deadhop has a PyPI organization, do step 2 from the organization so it owns
   the project.
2. **A pending trusted publisher.** On PyPI: *Your account → Publishing → Add a new pending
   publisher → GitHub*:

   | Field | Value |
   | --- | --- |
   | PyPI project name | `deadhop-client` |
   | Owner | `deadhop` |
   | Repository name | `client-py` |
   | Workflow name | `publish.yml` |
   | Environment name | `pypi` |

   A pending publisher does not reserve the name. It turns into the project's normal trusted
   publisher on the first successful upload.
3. **The `pypi` environment** on GitHub: *deadhop/client-py → Settings → Environments → New
   environment → `pypi`*. Under *Deployment branches and tags*, allow only tags matching `v*`.
   Add required reviewers if releases should wait for a person's approval.

No secrets are needed: the `pypi` job gets a short-lived token from PyPI through
`id-token: write`.

## Each release

1. Set the version in both places: `version` in `pyproject.toml` and `__version__` in
   `src/deadhop_client/_client.py`. Update the shared vectors first if the JavaScript client's
   rules changed (`tests/vectors.json`).
2. `just check && just package`, and the end-to-end tests against the regtest stack (README,
   *Develop*).
3. Commit, push to `main`, wait for CI.
4. Tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.

The workflow checks that the tag matches both version strings, runs the checks, builds the
sdist and wheel, installs the wheel in a fresh venv, then uploads to PyPI. A version already on
PyPI cannot be uploaded again: bump the version to retry a release that got as far as PyPI.

After the first release, change the README's install line to `pip install deadhop-client`, and
add the PyPI badge:

```md
[![PyPI](https://img.shields.io/pypi/v/deadhop-client?style=for-the-badge)](https://pypi.org/project/deadhop-client/)
```
