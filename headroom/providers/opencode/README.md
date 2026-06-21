# OpenCode Provider Integration

Routes [OpenCode](https://opencode.ai/) (75+ LLM providers) through the
Headroom context-compression proxy. All provider traffic — direct API calls,
user-configured custom providers, and Zen/Go subscriptions — is compressed
before reaching the LLM.

## Architecture

```
headroom wrap opencode
│
├─► Discover providers (opencode.json + auth.json)
│     ├─ Direct-call: anthropic, openai, deepseek, groq, together, ...
│     ├─ Custom:     mimo, minimax, + any user-configured provider
│     └─ Managed:    opencode (Zen), opencode-go (Go)
│
├─► Group by upstream URL, assign one port per unique upstream
│     Each proxy instance has its own OPENAI_TARGET_API_URL and
│     ANTHROPIC_TARGET_API_URL, forwarding to the provider's API host.
│
├─► Build overlay (OPENCODE_CONFIG_CONTENT)
│     Deep-merges at the highest config precedence so every provider
│     routes through its dedicated proxy port. No apiKey set — keys
│     are resolved from auth.json and environment variables.
│
├─► Start N proxy instances (one per unique upstream)
│     Starts on ports 8787, 8788, ... with progress indication [1/N].
│     Failed startups remove providers from the overlay (graceful deg).
│
└─► Launch opencode TUI
      On exit: all proxy instances terminated, ports freed.
```

## Features

| Feature | Mechanism |
|---------|-----------|
| Wrap (transient) | `headroom wrap opencode` — overlay via env var, zero disk mutation, per-provider ports |
| Unwrap | `headroom unwrap opencode` — restores `.headroom-bak` backup |
| Persistent install | `headroom install apply --target opencode` — surgical JSONC merge |
| Per-provider ports | Each unique upstream gets its own proxy port (v2) |
| Auto-discovery | Reads `opencode.json` + `auth.json` — no hardcoded provider list |
| Zen/Go routing | `opencode` and `opencode-go` get dedicated proxy instances |
| Per-project attribution | `/p/{project}` URL prefix stripped by `split_project_path` |
| JSONC support | 10-line stdlib comment stripper — no `commentjson` dep needed for wrap |

## Config Scope (Project vs Global)

OpenCode reads config from a precedence stack. Headroom's persistent install
respects the same locations:

| Scope | Path | Used by |
|-------|------|---------|
| **Project** | `./opencode.json`, `./opencode.jsonc` | Auto-discovered first. Only affects the current project. |
| **Global** | `~/.config/opencode/opencode.json`, `~/.config/opencode/opencode.jsonc` | Fallback if no project config exists. |

**Search order**: project first → global fallback. First found wins.

**Wrap (transient)** — never touches disk. Uses `OPENCODE_CONFIG_CONTENT` env var
(highest config precedence). No scope awareness needed.

**Install (persistent)** — `headroom install apply --target opencode` auto-detects
the config location (project first, global fallback), surgically merges baseURLs,
and creates a `.headroom-bak` backup.

## Usage

| Scenario | Command(s) |
|---|---|
| Daily use | `headroom wrap opencode` |
| CLI with a model | `headroom wrap opencode -- -m deepseek/deepseek-v4-flash` |
| Restore original config | `headroom unwrap opencode` |
| Check savings | `bash ~/Desktop/headroom-check.sh` |

## Limitations

### Routing

| Limitation | Detail | Workaround |
|------------|--------|------------|
| **Wrap: proxies stop on exit** | `headroom wrap opencode` ties proxy lifetime to opencode. Closing opencode = proxies stop. | Start proxy separately for multiple sessions: `headroom proxy --port 8787 &`, then `OPENCODE_CONFIG_CONTENT=... opencode` each time. |
| **OAuth providers** | `github-copilot`, `gitlab` use OAuth — cannot be re-pointed to local proxy. | Excluded from overlay automatically. |
| **Gemini via Zen** | Path mismatch: `/v1/models/` vs proxy's `/v1beta/models/` (3/45 Zen models). Requests still succeed through catch-all passthrough but without Gemini-specific compression. | Use direct Google provider instead. |
| **APIs without `/v1` prefix** | DeepSeek's native endpoint is `/chat/completions` (no `/v1`). Proxy appends `/v1/chat/completions`. DeepSeek accepts both — not all providers do. | Documented in `_KNOWN_UPSTREAMS`. |
| **MiniMax providers** | `minimax`, `minimax-coding-plan`, `minimax-cn-coding-plan` in auth.json have no known upstream defaults. | Add `baseURL` in `opencode.json` or contribute to `_KNOWN_UPSTREAMS`. |

### Compression

| Limitation | Detail |
|------------|--------|
| **Warm-up period** | Compression shows 0% savings for the first 2-3 turns. The proxy needs to stabilize conversation context before compressing aggressively. |
| **Small messages** | Single-turn calls (like `"say hi"`) are too small to compress meaningfully. Savings visible on multi-turn sessions with 10K+ token context. |
| **Strategy distribution** | `text` and `html` dominate early sessions. `code_aware` and `kompress` increase with sustained use. |

### Dependencies

| Dependency | Required for | Installed via |
|------------|-------------|--------------|
| `commentjson` | Persistent install (`headroom install apply`) | `pip install headroom-ai[reports]` |
| Standard library only | Transient wrap (`OPENCODE_CONFIG_CONTENT`) | No extras needed |

## Troubleshooting

### "Authentication Fails" or "Incorrect API key"

The proxy is forwarding your provider's API key to the wrong upstream. Check:

1. **Run `headroom wrap opencode` instead of a plain proxy.** Wrap starts one proxy per upstream so each provider's key reaches the correct API.
2. **Or**: restart the proxy with your provider's upstream:
   ```bash
   pkill -f "headroom proxy"
   OPENAI_TARGET_API_URL=https://api.deepseek.com headroom proxy --port 8787 &
   ```

### "No headroom proxy running"

The proxy is not running on any port. Start it:
```bash
headroom wrap opencode              # auto-starts + auto-stops
# or
headroom proxy --port 8787 &        # manual, stays running
```

### Savings showing 0%

Normal for the first 2-3 turns. Compression kicks in once conversation context stabilizes (3+ turns, 10K+ tokens). Check again after using opencode for a few minutes.

### Port conflict (address already in use)

```bash
lsof -i :8787                  # find what's on the port
pkill -f "headroom proxy"      # kill old proxy
```

## Verifying Headroom Is Active

### Live session check (all platforms)

```bash
bash ~/Desktop/headroom-check.sh
```

Scans all proxy ports (8787–8799) and shows per-provider breakdown:

```
  ▸ port 8789 — mimo (mimo-v2.5-pro)
    Compressions: 70 (html: 24, text: 35, smart_crusher: 8, code_aware: 3)
    This turn:    57,899 → 54,578 = 3,321 tokens saved
    Session:      78,451 tokens saved total
    Delta:        +6%
```

> Requires `curl` and `python3` — available on macOS, Linux, and WSL.

### During a live session

```bash
# Terminal 1: Wrap opencode
headroom wrap opencode -- -m deepseek/deepseek-v4-flash

# Terminal 2: Check live stats (quick single-port variant)
curl -s http://127.0.0.1:8787/stats | python3 -c "
import sys, json
d = json.load(sys.stdin)
print(f'Compressions: {sum(d[\"compressions_by_strategy\"].values())}')
print(f'Saved: {d[\"display_session\"][\"tokens_saved\"]:,} tokens')
"
```

### Post-session analysis

```bash
# Aggregate savings across all sessions
headroom perf --hours 24

# Agent-specific savings report
headroom agent-savings --check-perf --require-agents opencode

# Raw PERF records for opencode traffic
headroom perf --raw --format json | python3 -c "
import sys, json
for line in sys.stdin:
    r = json.loads(line)
    if r.get('client') == 'opencode':
        print(f'{r[\"timestamp\"]} | {r[\"model\"]} | saved: {r[\"tokens_saved\"]}')
"
```

## Supported Providers

Providers are auto-discovered from the user's `opencode.json` and `auth.json`.
No hardcoded list. Known upstream defaults are maintained for these providers:

| Provider | Upstream | Notes |
|----------|----------|-------|
| anthropic | api.anthropic.com/v1 | Anthropic Messages API |
| openai | api.openai.com/v1 | OpenAI Chat Completions |
| deepseek | api.deepseek.com | No `/v1` — uses `/chat/completions` |
| google | generativelanguage.googleapis.com/v1beta | Gemini API |
| opencode | opencode.ai/zen/v1 | Zen subscription |
| opencode-go | opencode.ai/zen/go/v1 | Go subscription |
| groq | api.groq.com/openai/v1 | OpenAI-compatible |
| together | api.together.xyz/v1 | OpenAI-compatible |
| fireworks | api.fireworks.ai/v1 | OpenAI-compatible |
| xai | api.x.ai/v1 | OpenAI-compatible |
| perplexity | api.perplexity.ai | No `/v1` |
| cerebras | api.cerebras.ai/v1 | OpenAI-compatible |
| mistral | api.mistral.ai/v1 | OpenAI-compatible |
| cohere | api.cohere.ai/v1 | OpenAI-compatible |

Providers not in this table need an explicit `baseURL` in `opencode.json` or a
contribution to the `_KNOWN_UPSTREAMS` dict in `runtime.py`.

## Test Coverage

```
tests/test_providers/test_opencode.py      31 tests   (unit — runtime functions)
tests/test_cli/test_wrap_opencode.py        7 tests   (integration — CLI commands)
tests/test_install/test_install_opencode.py 19 tests  (install — backup/restore)
                                          ───
                                           57 tests   total
```

| Module | What's tested |
|--------|--------------|
| `_strip_jsonc_comments` | 8 tests — no comments, line, block, string preservation, escape sequences, empty |
| `build_provider_upstream_map` | 10 tests — config-only, auth-only, localhost filter, priority, OAuth exclusion, empty, malformed JSON, JSONC |
| `has_zen_auth` | 4 tests — true, false, missing file, opencode-go |
| `build_overlay` | 5 tests — single, multiple, project prefix, no apiKey, empty portmap |
| `build_launch_env` | 2 tests — config content set, environ preserved |
| `proxy_base_url` | 2 tests — default port, custom port |
| `_surgical_merge` | 11 tests — merge, MCP preservation, compaction, crash guards (null, non-dict, list) |
| `apply_provider_scope` | 4 tests — backup/create, skip-no-config, skip-non-provider, double-apply |
| `revert_provider_scope` | 4 tests — restore, missing-backup, missing-key, double-revert |
| CLI (wrap command) | 7 tests — overlay shape, apiKey absence, zen detection, env preservation, args forwarding, prepare-only, agent_type |

### Live end-to-end (tested against opencode v1.14.41)

| Provider | Model | Through Proxy | Response |
|----------|-------|--------------|----------|
| DeepSeek | deepseek/deepseek-v4-flash | Port 8787 → api.deepseek.com | "Hi" |
| OpenCode Go | opencode-go/deepseek-v4-flash | Port 8788 → opencode.ai/zen | "Hi" |
| MIMO v2.5 Pro | mimo/mimo-v2.5-pro | Port 8789 → xiaomimimo.com | "Hi" |

## CI/CD Compatibility

- **Python tests**: All 57 tests auto-discovered by `pytest-split` via `tests/**/test_*.py`.
  Pass alongside CI precheck suite (109 smart_crusher tests, 0 failures).
- **Rust tests**: No Rust changes — `cargo fmt --check` + `cargo clippy` + `cargo test --workspace` unaffected.
- **Pre-commit**: `ruff check`, `ruff format --check`, `mypy headroom/` pass on all provider files.
- **commitlint**: Conventional commit format — all 19 commits on this branch follow the spec.

Run locally:
```bash
make ci-precheck-rust && uv run pytest tests/ -q
```

## Maintenance Notes

### Adding a new provider upstream

Add the provider's base URL to `_KNOWN_UPSTREAMS` in `runtime.py`:

```python
_KNOWN_UPSTREAMS: dict[str, str] = {
    ...
    "new-provider": "https://api.new-provider.com/v1",
}
```

The provider will be auto-discovered at next `headroom wrap opencode` as long
as the user has an API key in `auth.json`.

### Debugging provider routing

```bash
# See what upstreams would be used (dry run)
uv run headroom wrap opencode --prepare-only
# This prints the provider → port → upstream mapping

# Verify the overlay against live opencode
python3 -c "
import json
from headroom.providers.opencode import build_provider_upstream_map, build_overlay
upstreams = build_provider_upstream_map()
unique = {}
port_map = {}
base = 8787
for p, u in sorted(upstreams.items()):
    if u not in unique:
        unique[u] = base + len(unique)
    port_map[p] = unique[u]
overlay = build_overlay(port_map)
print(json.dumps(overlay, indent=2))
"
```
