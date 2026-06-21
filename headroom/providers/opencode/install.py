"""OpenCode persistent install: surgical JSONC merge of opencode.json baseURLs.

Uses ``commentjson`` for safe JSONC reading (comments, trailing commas).
On write, ``commentjson.dump`` emits clean JSON with ``indent=2`` — comments
from the original file are not preserved. The pre-install snapshot
(``.headroom-bak``) guarantees the original (including any comments) can
always be restored.

Merges ``provider.<name>.options.baseURL`` for:

* Core direct-call providers: ``anthropic``, ``deepseek``, ``openai``.
* Zen/Go provider: ``opencode`` — traffic routed to a second proxy that
  forwards to ``https://opencode.ai/zen/v1``.
* User-discovered custom providers (e.g. ``mimo``) — auto-detected from
  the user's ``opencode.json`` at install time.

``github-copilot`` and ``gitlab`` use OAuth to their respective hosts
and cannot be re-pointed to a local proxy.

All other keys — MCP servers, models, plugins, commands — are left unchanged.

``commentjson`` lives in the ``[reports]`` optional extra (alongside
``jinja2``). It is lazy-imported with a clear ``pip install`` message
when missing.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from headroom.install.models import ConfigScope, DeploymentManifest, ManagedMutation, ToolTarget

from .runtime import discover_user_providers, proxy_base_url

_BACKUP_SUFFIX = ".headroom-bak"

# Config file candidates per scope. opencode.json takes priority over
# opencode.jsonc (Vercel AI SDK config loader checks both but prefers .json).
_SCOPE_CANDIDATES: dict[str, list[str]] = {
    "project": ["opencode.json", "opencode.jsonc"],
    "global": [
        str(Path.home() / ".config" / "opencode" / "opencode.json"),
        str(Path.home() / ".config" / "opencode" / "opencode.jsonc"),
    ],
}


def _commentjson():
    try:
        import commentjson  # lazy, in [reports] extra
    except ImportError as e:
        raise ImportError(
            "commentjson is required for OpenCode persistent install. "
            "Install with: pip install headroom-ai[reports]"
        ) from e

    return commentjson


def _find_config(scope: str = "project") -> tuple[Path, dict] | None:
    """Return ``(path, parsed_dict)`` for the first existing config in *scope*.

    ``scope`` is ``"project"`` (cwd) or ``"global"`` (~/.config/opencode/).
    Returns ``None`` when no config file exists in that scope — the caller
    should skip silently.
    """
    cjson = _commentjson()
    candidates = _SCOPE_CANDIDATES.get(scope, _SCOPE_CANDIDATES["project"])
    # Only "project" and "global" are used by apply_provider_scope.
    for candidate in candidates:
        p = Path(candidate).expanduser().resolve()
        if p.exists():
            with p.open() as f:
                return p, cjson.load(f)
    return None  # No config found in this scope — caller skips silently


def _surgical_merge(config: dict, port: int) -> dict:
    """Modify only ``provider.<name>.options.baseURL``. Preserves everything else.

    Defends against every malformed config shape the merge could encounter:
    - ``"provider": null`` — container is non-dict, bail out.
    - ``"provider": {"anthropic": null}`` — JSON null value, replace with dict.
    - ``"provider": {"anthropic": {"options": "disabled"}}`` — non-dict options, skip.
    - Individual provider value being a non-dict string/list — skip.
    """
    providers = config.setdefault("provider", {})
    if not isinstance(providers, dict):
        return config  # Malformed container — leave unchanged, do not crash

    url = proxy_base_url(port)

    # Core providers + zen/go (always merged).
    for name in ("anthropic", "deepseek", "openai", "opencode"):
        prov = providers.get(name)
        if prov is None:
            providers[name] = {"options": {"baseURL": url}}
            continue
        if not isinstance(prov, dict):
            continue  # Non-dict value — leave as-is, don't crash
        opts = prov.get("options")
        if not isinstance(opts, dict):
            prov["options"] = {"baseURL": url}
        else:
            opts["baseURL"] = url

    # User-discovered custom providers (e.g. mimo).
    for prov_name in discover_user_providers():
        if prov_name in providers:
            prov = providers[prov_name]
            if not isinstance(prov, dict):
                continue
            opts = prov.get("options")
            if not isinstance(opts, dict):
                prov["options"] = {"baseURL": url}
            else:
                opts["baseURL"] = url

    return config


def build_install_env(*, port: int, backend: str) -> dict[str, str]:
    """Persistent install env for opencode is empty — config is JSON, not env vars."""
    return {}


def apply_provider_scope(manifest: DeploymentManifest) -> ManagedMutation | None:
    """Surgically merge Headroom baseURLs into the active opencode.json.

    Auto-detects the config path: project ``./opencode.json`` first,
    falling back to global ``~/.config/opencode/opencode.json``.
    """
    if manifest.scope != ConfigScope.PROVIDER.value:
        return None

    # Auto-detect location: project first, then global.
    found: tuple[Path, dict] | None = None
    for scope in ("project", "global"):
        found = _find_config(scope)
        if found is not None:
            break

    if found is None:
        return None  # No opencode config file found in any scope

    path, config = found
    backup = path.with_name(path.name + _BACKUP_SUFFIX)
    if not backup.exists():
        shutil.copy2(path, backup)

    merged = _surgical_merge(config, port=manifest.port)
    cjson = _commentjson()
    with path.open("w") as f:
        cjson.dump(merged, f, indent=2)

    return ManagedMutation(
        target=ToolTarget.OPENCODE.value,
        kind="jsonc-merge",
        path=str(path),
        data={"backup": str(backup), "scope": scope},
    )


def revert_provider_scope(mutation: ManagedMutation, manifest: DeploymentManifest) -> None:
    """Restore opencode.json from the pre-install backup, then delete it."""
    del manifest
    if mutation.path is None or "backup" not in mutation.data:
        return
    backup = Path(mutation.data["backup"])
    if not backup.exists():
        return
    target = Path(mutation.path)
    shutil.copy2(backup, target)
    backup.unlink()  # Clean up the backup; revert is complete
