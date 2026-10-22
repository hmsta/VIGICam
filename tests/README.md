# Local regression tests

Install `tests/requirements.txt` into a virtual environment and run
`python -m pytest -q` from the repository root.

These tests exercise the actual protocol/client modules with synthetic camera
responses and minimal Home Assistant boundary stubs. They do not require camera
credentials, import private captures, or start Home Assistant. They do not replace
a live Home Assistant and camera compatibility test.
