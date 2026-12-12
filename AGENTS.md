# Repository Instructions

## Scope

- This is a Home Assistant custom integration, not a standalone service.
- Runtime code lives in `custom_components/miner/`; bootstrap is `__init__.py`, polling is in `coordinator.py`, discovery is in `discovery.py`, and configuration flows are in `config_flow.py`.
- The integration exposes `sensor`, `binary_sensor`, `switch`, `button`, and `number` platforms. Miner actions are implemented in the entity platforms.
- Miner discovery and control use `pyasic-rs` (imported as `pyasic_rs`), the Python bindings for `asic-rs`.
- `legacy_bosminer.py` reads Braiins OS+ releases before 21.09, which have no GraphQL API, over the cgminer RPC API on port 4028. Discovery, the config flow, and the coordinator use it only when asic-rs returns no miner and `/graphql` answers 404. It needs no credentials and has no controls: its `supports_*` flags are false.
- Polling defaults to 30 seconds and is configurable through entry options from 10 to 600 seconds; defaults and bounds live in `const.py`.
- Startup discovery scans Home Assistant's default IPv4 subnet, its own /24 first when the subnet is wider, and starts confirmation flows for supported, unconfigured miners.

## Commands

- Prefer f-strings (`f"{value}"`) for Python string interpolation, including log messages, instead of `%` formatting or `.format()`. Preserve Home Assistant translation placeholders in JSON.
- Use the configured project interpreter and virtual environment for Python commands.
- Prefer `uv sync` when available to install dependencies declared in `pyproject.toml` and synchronize the project environment. Otherwise, use `python -m pip install -r requirements.txt` with the project interpreter. CI currently uses pip.
- `python -m ruff check .` is the non-mutating lint check.
- `python -m unittest discover -s tests` runs the unit tests. The legacy Braiins OS+ tests serve scrubbed replies from a real S9 (`tests/fixtures/`) through a fake miner on localhost. Real miner communication and control still require a reachable physical or emulated miner.
- `pre-commit install` installs repository hooks; `pre-commit run --all-files` runs them. Hooks include Ruff fixes, formatting, and Prettier and can modify files; inspect the diff afterward.
- The local `uv-export` hook requires `uv` on `PATH` and regenerates `requirements.txt` from the project dependencies and `uv.lock`. After dependency changes, stage any updated lockfile and requirements file and retry the commit.

## CI and Dependencies

- CI runs Ruff, HACS validation, and Hassfest; it does not currently run the unit tests or provide a full integration test environment.
- `pyproject.toml` declares the supported Python range; the Ruff CI workflow uses Python 3.14. Check these files before changing tooling.
- Declare the runtime `pyasic-rs` requirement in `custom_components/miner/manifest.json` and keep its pin synchronized with `pyproject.toml` and `requirements.txt`. Home Assistant manages runtime dependency installation.
- Integration release versions live in `manifest.json` and `pyproject.toml`; `.github/workflows/release.yml` updates both and generates the changelog and release tag.
- Do not edit `CHANGELOG.md`; it is generated automatically by the release workflow.
- Treat `requirements.txt` as generated output; change dependencies in `pyproject.toml` and regenerate it with `pre-commit run uv-export --all-files`.

## Safety

- Do not commit `.venv`, Home Assistant databases, logs, `.storage`, `__pycache__`, credentials, or local runtime artifacts.
- Never log miner credentials or full miner objects at debug level.
- Scrub pool workers, IP addresses, and other personal data from captured miner replies before adding them to `tests/fixtures/`.
- Read relevant integration code and preserve existing config-entry behavior before changing entity IDs, services, polling, or credential handling.
- Preserve cached device profiles stored through Home Assistant's `Store`: they allow entries and entities to load while a miner is offline. Do not move profile updates into config-entry data, which can trigger reload loops.
