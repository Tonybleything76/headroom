"""Tests for the OpenCode persistent install module.

Verifies surgical JSONC merge, backup/restore cycle, and edge-case handling.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from headroom.install.models import ConfigScope, DeploymentManifest, ManagedMutation, ToolTarget


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_manifest(port: int = 8787, scope: str = "provider") -> DeploymentManifest:
    return DeploymentManifest(
        profile="test",
        preset="persistent-service",
        runtime_kind="python",
        supervisor_kind="service",
        scope=scope,
        provider_mode="manual",
        targets=["opencode"],
        port=port,
        host="127.0.0.1",
        backend="anthropic",
    )


def _opencode_config(extra: dict | None = None) -> dict:
    """A realistic opencode.json skeleton for testing."""
    base = {
        "$schema": "https://opencode.ai/config.json",
        "compaction": {"auto": True},
        "provider": {
            "mimo": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "MiMo",
                "options": {
                    "baseURL": "https://example.com/v1",
                    "apiKey": "sk-test",
                },
            }
        },
        "mcp": {"context7": {"type": "remote", "url": "https://mcp.example.com/mcp"}},
    }
    if extra:
        _deep_update(base, extra)
    return base


def _deep_update(target: dict, source: dict) -> None:
    """Recursively update target with source (mimics what opencode does)."""
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_update(target[key], value)
        else:
            target[key] = value


# ---------------------------------------------------------------------------
# Surgical merge: provider preservation
# ---------------------------------------------------------------------------


def test_surgical_merge_preserves_other_providers(tmp_path: Path) -> None:
    """Custom providers (like 'mimo') are untouched after the merge."""
    config = _opencode_config()
    config_path = tmp_path / "opencode.json"
    config_path.write_text(json.dumps(config, indent=2))

    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    providers = merged["provider"]

    # Anthropic, OpenAI, and opencode are added
    assert "anthropic" in providers
    assert "openai" in providers
    assert "opencode" in providers
    assert providers["anthropic"]["options"]["baseURL"] == "http://127.0.0.1:8787/v1"

    # Custom provider is routed through proxy (baseURL overridden)
    assert "mimo" in providers
    assert providers["mimo"]["options"]["baseURL"] == "http://127.0.0.1:8787/v1"
    # apiKey preserved from original config
    assert providers["mimo"]["options"]["apiKey"] == "sk-test"


def test_surgical_merge_preserves_mcp_section(tmp_path: Path) -> None:
    """The MCP servers section survives the merge unchanged."""
    config = _opencode_config()
    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    assert "mcp" in merged
    assert "context7" in merged["mcp"]
    assert merged["mcp"]["context7"]["type"] == "remote"


def test_surgical_merge_preserves_compaction(tmp_path: Path) -> None:
    """Non-provider top-level keys (compaction, watcher, etc.) are left alone."""
    config = _opencode_config()
    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    assert merged.get("compaction", {}).get("auto") is True


# ---------------------------------------------------------------------------
# Edge case: non-dict provider values
# ---------------------------------------------------------------------------


def test_surgical_merge_skips_non_dict_providers(tmp_path: Path) -> None:
    """Malformed config where a provider value is a string is handled gracefully."""
    config = _opencode_config()
    config["provider"]["anthropic"] = "disabled"

    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    # The 'disabled' string is preserved, not overwritten
    assert merged["provider"]["anthropic"] == "disabled"
    # openai was not malformed, so it gets a baseURL
    assert merged["provider"]["openai"]["options"]["baseURL"] == "http://127.0.0.1:8787/v1"


def test_surgical_merge_handles_missing_provider_key(tmp_path: Path) -> None:
    """A config with no 'provider' key at all gets one created."""
    config = {"$schema": "https://opencode.ai/config.json"}
    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    assert "provider" in merged
    assert merged["provider"]["anthropic"]["options"]["baseURL"] == "http://127.0.0.1:8787/v1"
    assert merged["provider"]["openai"]["options"]["baseURL"] == "http://127.0.0.1:8787/v1"


def test_surgical_merge_handles_null_provider_container(tmp_path: Path) -> None:
    """Config with 'provider': null must not crash."""
    config: dict = {"$schema": "https://opencode.ai/config.json", "provider": None}  # type: ignore[dict-item]
    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    assert merged["provider"] is None


def test_surgical_merge_handles_non_dict_provider_container(tmp_path: Path) -> None:
    """Config with 'provider': 'disabled' (string, not dict) must not crash."""
    config: dict = {"$schema": "https://opencode.ai/config.json", "provider": "disabled"}  # type: ignore[dict-item]
    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    assert merged["provider"] == "disabled"


def test_surgical_merge_handles_null_sub_provider(tmp_path: Path) -> None:
    """Provider entry set to JSON null must not crash — replaces with dict."""
    config = _opencode_config()
    config["provider"]["anthropic"] = None  # type: ignore[dict-item]

    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    assert merged["provider"]["anthropic"] == {"options": {"baseURL": "http://127.0.0.1:8787/v1"}}


def test_surgical_merge_handles_non_dict_options(tmp_path: Path) -> None:
    """Provider options set to a non-dict must not crash — replaced with fresh dict."""
    config = _opencode_config()
    config["provider"]["anthropic"] = {"options": "incomplete"}  # type: ignore[dict-item]

    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    assert merged["provider"]["anthropic"]["options"] == {"baseURL": "http://127.0.0.1:8787/v1"}


def test_surgical_merge_handles_provider_list_value(tmp_path: Path) -> None:
    """Provider set to a list (e.g. []) must not crash — left as-is."""
    config = _opencode_config()
    config["provider"]["anthropic"] = []  # type: ignore[dict-item]

    from headroom.providers.opencode.install import _surgical_merge

    merged = _surgical_merge(config, port=8787)
    assert merged["provider"]["anthropic"] == []


# ---------------------------------------------------------------------------
# apply / revert cycle
# ---------------------------------------------------------------------------


def test_apply_creates_backup_and_writes_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """apply_provider_scope creates a .headroom-bak backup and modifies the config."""
    config = _opencode_config()
    config_path = tmp_path / "opencode.json"
    config_path.write_text(json.dumps(config, indent=2))
    monkeypatch.chdir(tmp_path)

    from headroom.providers.opencode.install import _SCOPE_CANDIDATES, apply_provider_scope

    # Suppress global config lookup during test
    saved_global = _SCOPE_CANDIDATES["global"]
    _SCOPE_CANDIDATES["global"] = [str(tmp_path / "_nonexistent_.json")]

    manifest = _make_manifest()
    mutation = apply_provider_scope(manifest)

    _SCOPE_CANDIDATES["global"] = saved_global

    assert mutation is not None
    assert mutation.target == "opencode"
    assert mutation.kind == "jsonc-merge"
    assert mutation.path == str(config_path)

    # Backup exists
    backup_path = tmp_path / "opencode.json.headroom-bak"
    assert backup_path.exists()

    # Config was modified
    modified = json.loads(config_path.read_text())
    assert modified["provider"]["anthropic"]["options"]["baseURL"] == "http://127.0.0.1:8787/v1"

    # Original is in the backup
    original = json.loads(backup_path.read_text())
    assert original["provider"]["mimo"]["options"]["baseURL"] == "https://example.com/v1"
    assert "anthropic" not in original["provider"]


def test_revert_restores_original_and_deletes_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """revert_provider_scope restores the original file and removes the backup."""
    config = _opencode_config()
    config_path = tmp_path / "opencode.json"
    backup_path = tmp_path / "opencode.json.headroom-bak"

    config_path.write_text(json.dumps(config, indent=2))
    shutil.copy2(config_path, backup_path)

    from headroom.providers.opencode.install import revert_provider_scope

    mutation = ManagedMutation(
        target="opencode",
        kind="jsonc-merge",
        path=str(config_path),
        data={"backup": str(backup_path), "scope": "project"},
    )
    manifest = _make_manifest()

    revert_provider_scope(mutation, manifest)

    # File is restored
    restored = json.loads(config_path.read_text())
    assert restored == config

    # Backup is deleted
    assert not backup_path.exists()


def test_apply_skips_when_no_config_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When no opencode.json exists, apply_provider_scope returns None silently."""
    monkeypatch.chdir(tmp_path)

    from headroom.providers.opencode.install import _SCOPE_CANDIDATES, apply_provider_scope

    # Suppress global config lookup — the user may have a real one
    saved_global = _SCOPE_CANDIDATES["global"]
    _SCOPE_CANDIDATES["global"] = [str(tmp_path / "_nonexistent_.json")]

    manifest = _make_manifest()
    mutation = apply_provider_scope(manifest)

    _SCOPE_CANDIDATES["global"] = saved_global

    assert mutation is None


def test_apply_skips_non_provider_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scope other than 'provider' returns None without touching any files."""
    config = _opencode_config()
    config_path = tmp_path / "opencode.json"
    config_path.write_text(json.dumps(config, indent=2))
    monkeypatch.chdir(tmp_path)

    from headroom.providers.opencode.install import apply_provider_scope

    manifest = _make_manifest(scope="user")
    mutation = apply_provider_scope(manifest)

    assert mutation is None

    # Config file was not modified
    assert json.loads(config_path.read_text()) == config


def test_revert_handles_missing_backup_gracefully(tmp_path: Path) -> None:
    """Revert with a missing backup file is a safe no-op."""
    from headroom.providers.opencode.install import revert_provider_scope

    mutation = ManagedMutation(
        target="opencode",
        kind="jsonc-merge",
        path="/nonexistent.json",
        data={"backup": "/nonexistent.json.headroom-bak", "scope": "project"},
    )
    manifest = _make_manifest()

    # Should not raise; should not crash
    revert_provider_scope(mutation, manifest)


def test_revert_handles_missing_backup_key(tmp_path: Path) -> None:
    """Revert with a mutation that has no 'backup' key is a safe no-op."""
    from headroom.providers.opencode.install import revert_provider_scope

    mutation = ManagedMutation(
        target="opencode",
        kind="jsonc-merge",
        path="/nonexistent.json",
        data={},
    )
    manifest = _make_manifest()

    revert_provider_scope(mutation, manifest)


# ---------------------------------------------------------------------------
# build_install_env
# ---------------------------------------------------------------------------


def test_build_install_env_returns_empty_dict() -> None:
    """OpenCode config is JSON, not env vars, so the install env is empty."""
    from headroom.providers.opencode.install import build_install_env

    result = build_install_env(port=8787, backend="anthropic")
    assert result == {}


def test_double_apply_does_not_clobber_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second apply leaves the original backup intact (created on first apply only)."""
    config = _opencode_config()
    config_path = tmp_path / "opencode.json"
    config_path.write_text(json.dumps(config, indent=2))
    monkeypatch.chdir(tmp_path)

    from headroom.providers.opencode.install import apply_provider_scope

    manifest = _make_manifest()

    first = apply_provider_scope(manifest)
    backup = tmp_path / "opencode.json.headroom-bak"
    first_backup = backup.read_text()

    second = apply_provider_scope(manifest)
    second_backup = backup.read_text()

    assert first_backup == second_backup, "Backup should not be overwritten on second apply"
    assert first is not None
    assert second is not None


def test_double_revert_is_safe_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second revert is a safe no-op after the first revert deleted the backup."""
    config = _opencode_config()
    config_path = tmp_path / "opencode.json"
    config_path.write_text(json.dumps(config, indent=2))
    monkeypatch.chdir(tmp_path)

    from headroom.providers.opencode.install import apply_provider_scope, revert_provider_scope

    manifest = _make_manifest()
    mutation = apply_provider_scope(manifest)
    assert mutation is not None

    # First revert: restores + deletes backup
    revert_provider_scope(mutation, manifest)
    assert json.loads(config_path.read_text()) == config

    # Second revert: backup missing → safe no-op
    revert_provider_scope(mutation, manifest)
    assert json.loads(config_path.read_text()) == config
