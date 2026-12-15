# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

cc-switcher (`ccs`) is a macOS-only Python package (menu bar app via `rumps`, plus a CLI) that switches Claude Code accounts by replacing **only** the `claudeAiOauth` part of the `Claude Code-credentials` Keychain item, leaving `mcpOAuth` / `mcpOAuthClientConfig` alone so MCP sign-ins survive switches. It also monitors per-account usage and keeps a portable, secret-free MCP profile. README.md explains user-facing behaviour; `docs/INSTALL.md` and `docs/MCP.md` cover install and the MCP profile.

## Commands

```bash
uv run --python 3.12 --extra dev pytest                        # full suite (addopts already has -q)
uv run --python 3.12 --extra dev pytest tests/test_switcher.py # one file
uv run --python 3.12 --extra dev pytest tests/test_creds.py::test_name
uv run --python 3.12 -m cc_switcher --help                     # run the CLI from source
scripts/install.sh [--no-agent]                                # install as a uv tool into ~/.local/bin (restarts the menu bar agent)
```

`uv run` creates `.venv/` (git-ignored) and an untracked `uv.lock`; the repo does not commit a lockfile. There is no linter or formatter configured. The version lives in `pyproject.toml` and is also quoted in `docs/INSTALL.md`.

Running `scripts/install.sh`, `ccs` commands or the menu bar against this Mac touches the **real** Keychain and Claude login — do that only when explicitly asked.

## Test harness (read before writing tests)

`tests/conftest.py` has autouse fixtures that make the suite safe on a Mac holding real credentials:
- every `cc_switcher.keychain` function is replaced by an in-memory `FakeKeychain` (with `before_read`/`after_read` hooks to simulate Claude Code writing concurrently, and `fail_writes_for`);
- `CC_SWITCHER_HOME` points at a tmp dir, so `~/.claude.json` and `~/.config/cc-switcher` are fake;
- `subprocess.*` and `urllib` are blocked and raise `AssertionError`.

Tests needing a subprocess or HTTP response must inject a fake via the function's `runner=` / `opener=` / `http_post=` parameter (or monkeypatch that module's attribute). Use the `samples` fixture (`make_login`, `make_oauth_account`, `ACCOUNT_A/B`, `SAMPLE_MCP_OAUTH`) for credential shapes.

## Invariants

Defined in `plans/cc-switcher-implementation-plan.md` and cited in code as `(I1)`…`(I8)`. Changes must preserve them:

- **I1** The live item is only ever written as `creds.merge_login(<freshly read live blob>, login)` or via `creds.restore_missing_mcp` / `restore_wiped_mcp` — MCP state is never swapped or lost.
- **I2** Saved items (`cc-switcher:<accountUuid>:<orgUuid>`) hold only `{"claudeAiOauth": {...}}` (`creds.saved_item`).
- **I3** Never refresh the live login (shared with running Claude Code sessions). "Not live" is decided while holding the app lock.
- **I4** The active account is derived from the live token's identity, never from a stored flag.
- **I5** Before overwriting the live login, save it into its account's item (auto-import if unregistered).
- **I6** Every public read-then-write takes `fsutil.app_lock()` exactly once at the top; it is **not re-entrant**. Public functions delegate to `_..._locked` helpers that never take it. Never hold it across `claude auth login` or HTTP calls. Known exceptions: the Claude renewal child (up to 90 s) and `http_transport.probe_anthropic()` (a credential-free HEAD with a 5 s socket timeout, though DNS can add more) both run under it; do not add more.
- **I7** No secrets in files, logs, argv (when avoidable), exceptions or notifications. App files are `0600` in a `0700` dir, written atomically (`fsutil.atomic_write_json`).
- **I8** Call collaborators through the module attribute (`from cc_switcher import keychain; keychain.read(...)`), never `from cc_switcher.keychain import read`, or the test fakes won't apply. Paths are functions in `paths.py` for the same reason.

## Architecture

Layering, bottom to top:

- **Pure / data:** `models.py` (dataclasses: `Account`, `Settings`, `UsageSnapshot`, …), `creds.py` (blob parsing/merging, no I/O), `autoswitch.py` (decisions only, `now` injectable).
- **System adapters:** `keychain.py` (wraps `/usr/bin/security`; writes go via `security -i` with hex payload so secrets stay off argv and Claude Code keeps Keychain access — items are updated in place, never deleted and re-added), `paths.py` (all paths/service names; env overrides `CC_SWITCHER_HOME`, `CC_SWITCHER_DIR`, `CC_SWITCHER_CLAUDE_PATH`, `CLAUDE_CONFIG_DIR`), `fsutil.py` (atomic writes, cross-process lock), `claude_state.py` (read-modify-write of only `oauthAccount` in `~/.claude.json`, with a re-stat before replace to detect concurrent Claude Code writes), `store.py` (accounts/settings JSON; does not lock — callers do), `http_transport.py` (urllib opener that sends no User-Agent and verifies TLS through `truststore`, i.e. the macOS keychain, so TLS-inspecting proxies such as Netskope work; also `probe_anthropic` and `classify_transport_error`).
- **Core:** `switcher.py` (import/save/switch/add/remove; a switch saves the live login, writes the merged blob, reads back and verifies, restores vanished MCP stores, then updates `oauthAccount`, rolling back the login if that fails). `tokens.access_token_for` picks a usable access token: the live account's is only read (`TokenStale` if expired); an expired *inactive* login is renewed through `claude_refresh` (see below). A recovery journal or login marker blocks only mutations (saving a kept login, renewing); reading a token that is already valid still works. Before renewing it runs `http_transport.probe_anthropic()` so no Claude child is started while Anthropic is unreachable (`NetworkUnavailable` carries `tls_untrusted` or `network`). Note the `tokens.py` module docstring still describes the old direct-refresh design.
- **Renewal:** `claude_refresh.py` is the experimental, opt-in (`claude_refresh_enabled`, default false) renewal path: it runs a noninteractive Claude Code child in an isolated config dir and Keychain item, with a crash journal that deliberately blocks further credential mutations until manual recovery, and per-grant retry blocks. If the child leaves its private copy with both tokens blank (the shape Claude writes when it rejects a grant) and nothing else, `refresh_locked` releases the journal, deletes the copy, and raises `LoginRejected` (retry after `REJECTED_RETRY_SECONDS`); a second clear of the same grant raises `NeedsLogin`. Any other unreadable copy still demands manual recovery. `refresh_schedule.py` enforces ≥180 s between invocations across processes (in-flight marker survives crashes). CCS itself must never make an OAuth token POST (`oauth.py` only interprets expiry). The design rationale and review focus are in `plans/CCS-CLAUDE-DRIVEN-REFRESH-implementation-plan.md` and `plans/CCS-REFRESH-SPACING-implementation-plan.md`.
- **Usage:** `usage.py` fetches/parses the undocumented OAuth usage and reset-status endpoints; parsing must tolerate unknown/codename fields and never raise on unrecognised shapes. Failures map to stable `UsageError.code`s. `monitor.py` refreshes all accounts, keeps the last good snapshot on transient failures (marked stale; only `PERMANENT_ERRORS` clear it), tracks 429 backoff, appends JSONL history and dedupes alerts across restarts.
- **MCP profile:** `mcp_profile.py` only *reads* `~/.claude.json`; changes go through `claude mcp add-json/remove`. Exported profiles replace secret-looking values with `${CCS_<NAME>_<KEY>}` placeholders. Because `claude mcp remove` deletes the server's token, updates snapshot and restore the `mcpOAuth` entry under the lock.
- **Front ends:** `cli.py` (argparse; each `cmd_*` handler imports its modules lazily so `--version`/`--help` survive a broken module and tests can swap modules; exit codes 0/1/2, `CCS_DEBUG=1` for tracebacks). `menubar.py` (rumps): callbacks run on the main thread and must never touch Keychain, network or subprocesses — that work runs on daemon worker threads that hand UI updates back via `_on_main`; refresh cycles are coalesced. The module must import without rumps/AppKit. `launchagent.py` installs the login LaunchAgent through an injectable `runner`.

## Repo conventions

- Design and implementation plans live in `plans/` (`CCS-<TOPIC>-implementation-plan.md`); read the relevant one before changing renewal, spacing, import or header behaviour.
- `ref/` is git-ignored (local reference material).
