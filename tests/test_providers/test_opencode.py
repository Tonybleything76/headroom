"""Tests for OpenCode provider runtime functions.

Pure unit tests — no CLI runner, no integration. Each function in
``headroom.providers.opencode.runtime`` is tested in isolation against
mocked config files in ``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from headroom.providers.opencode import runtime as rt


# ═════════════════════════════════════════════════════════════════════════
# Helpers
# ═════════════════════════════════════════════════════════════════════════


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect config-path constants and Path.home to *tmp_path*.

    ``_USER_CONFIG_PATHS`` is a module-level constant evaluated at import
    time — monkeypatching it is the only way to prevent disk reads from
    the developer's real ``~/.config/opencode/`` during unit tests.
    """
    monkeypatch.setattr(
        rt,
        "_USER_CONFIG_PATHS",
        [tmp_path / "opencode.json", tmp_path / "opencode.jsonc"],
    )
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def _write_opencode_json(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, indent=2), encoding="utf-8")


def _write_auth_json(path: Path, content: dict) -> None:
    (path / ".local" / "share" / "opencode").mkdir(parents=True, exist_ok=True)
    auth_path = path / ".local" / "share" / "opencode" / "auth.json"
    auth_path.write_text(json.dumps(content, indent=2), encoding="utf-8")


# ═════════════════════════════════════════════════════════════════════════
# _strip_jsonc_comments
# ═════════════════════════════════════════════════════════════════════════


class TestStripJsoncComments:
    def test_no_comments(self) -> None:
        text = '{"key": "value"}'
        assert rt._strip_jsonc_comments(text) == text

    def test_line_comment(self) -> None:
        text = '{// comment\n"key": "value"}'
        result = rt._strip_jsonc_comments(text)
        assert '"key"' in result
        assert "comment" not in result

    def test_block_comment(self) -> None:
        text = '{"key": /* inline */ "value"}'
        result = rt._strip_jsonc_comments(text)
        assert '"key":  "value"' in result
        assert "inline" not in result

    def test_multiline_block_comment(self) -> None:
        text = '{\n  /* multi\n     line */\n  "key": 1\n}'
        result = rt._strip_jsonc_comments(text)
        assert "multi" not in result
        assert '"key": 1' in result

    def test_comment_inside_string_preserved(self) -> None:
        # "//" inside a string literal should survive.
        text = '{"url": "https://example.com//path"}'
        assert "//path" in rt._strip_jsonc_comments(text)

    def test_block_comment_inside_string_preserved(self) -> None:
        # "/* */" inside a string literal should survive.
        text = '{"note": "this /* is */ a string"}'
        assert "/* is */" in rt._strip_jsonc_comments(text)

    def test_escape_sequences_in_string(self) -> None:
        # \" inside a string should not confuse the comment parser.
        text = '{"msg": "hello \\"world\\""}  // trailing comment'
        result = rt._strip_jsonc_comments(text)
        assert "hello" in result
        assert "world" in result
        assert "trailing" not in result

    def test_empty_string(self) -> None:
        assert rt._strip_jsonc_comments("") == ""


# ═════════════════════════════════════════════════════════════════════════
# build_provider_upstream_map
# ═════════════════════════════════════════════════════════════════════════


class TestBuildProviderUpstreamMap:
    def test_config_only(self, isolated_home: Path) -> None:
        _write_opencode_json(
            isolated_home / "opencode.json",
            {"provider": {"openai": {"options": {"baseURL": "https://api.openai.com/v1"}}}},
        )
        result = rt.build_provider_upstream_map()
        assert result == {"openai": "https://api.openai.com/v1"}

    def test_auth_only(self, isolated_home: Path) -> None:
        _write_auth_json(
            isolated_home,
            {"openai": {"type": "api", "key": "sk-test"}},
        )
        result = rt.build_provider_upstream_map()
        assert "openai" in result
        assert result["openai"] == "https://api.openai.com/v1"

    def test_localhost_baseurls_filtered(self, isolated_home: Path) -> None:
        # baseURLs pointing to 127.0.0.1 (left by a prior install) are rejected.
        _write_opencode_json(
            isolated_home / "opencode.json",
            {
                "provider": {
                    "openai": {"options": {"baseURL": "http://127.0.0.1:8787/v1"}},
                    "anthropic": {"options": {"baseURL": "http://localhost:1234/v1"}},
                    "deepseek": {"options": {"baseURL": "https://api.deepseek.com"}},
                }
            },
        )
        result = rt.build_provider_upstream_map()
        assert "openai" not in result
        assert "anthropic" not in result
        assert result == {"deepseek": "https://api.deepseek.com"}

    def test_config_priority_over_auth(self, isolated_home: Path) -> None:
        # Config baseURL overrides the known default for an authed provider.
        _write_opencode_json(
            isolated_home / "opencode.json",
            {"provider": {"openai": {"options": {"baseURL": "https://custom.openai.com/v1"}}}},
        )
        _write_auth_json(isolated_home, {"openai": {"type": "api", "key": "sk-test"}})
        result = rt.build_provider_upstream_map()
        assert result["openai"] == "https://custom.openai.com/v1"

    def test_oauth_excluded(self, isolated_home: Path) -> None:
        # OAuth entries (github-copilot, gitlab) are not routable.
        _write_auth_json(
            isolated_home,
            {"github-copilot": {"type": "oauth", "key": "gho-test"}},
        )
        result = rt.build_provider_upstream_map()
        assert "github-copilot" not in result

    def test_oauth_type_not_api_skipped(self, isolated_home: Path) -> None:
        _write_auth_json(
            isolated_home,
            {"my-service": {"type": "oauth"}},
        )
        result = rt.build_provider_upstream_map()
        assert "my-service" not in result

    def test_empty_no_files(self, isolated_home: Path) -> None:
        # No config, no auth — returns empty dict.
        result = rt.build_provider_upstream_map()
        assert result == {}

    def test_malformed_json(self, isolated_home: Path) -> None:
        # Invalid JSON is skipped gracefully.
        (isolated_home / "opencode.json").write_text("{broken", encoding="utf-8")
        _write_auth_json(isolated_home, {"openai": {"type": "api", "key": "sk-test"}})
        result = rt.build_provider_upstream_map()
        # Config parsing failed, but auth.json should still be used.
        assert "openai" in result

    def test_provider_is_empty_dict(self, isolated_home: Path) -> None:
        _write_opencode_json(isolated_home / "opencode.json", {"provider": {}})
        _write_auth_json(isolated_home, {"openai": {"type": "api", "key": "sk-test"}})
        result = rt.build_provider_upstream_map()
        # Empty provider dict from config, but auth.json provides openai.
        assert "openai" in result

    def test_jsonc_line_comment(self, isolated_home: Path) -> None:
        # JSONC with // comments parses correctly.
        (isolated_home / "opencode.json").write_text(
            '{\n  // this is a comment\n  "provider": {"openai": {"options": {"baseURL": "https://api.openai.com/v1"}}}\n}',
            encoding="utf-8",
        )
        result = rt.build_provider_upstream_map()
        assert result == {"openai": "https://api.openai.com/v1"}


# ═════════════════════════════════════════════════════════════════════════
# has_zen_auth
# ═════════════════════════════════════════════════════════════════════════


class TestHasZenAuth:
    def test_true(self, isolated_home: Path) -> None:
        _write_auth_json(isolated_home, {"opencode": {"type": "api", "key": "sk-zen"}})
        assert rt.has_zen_auth() is True

    def test_false(self, isolated_home: Path) -> None:
        _write_auth_json(isolated_home, {"openai": {"type": "api", "key": "sk-test"}})
        assert rt.has_zen_auth() is False

    def test_missing_file(self, isolated_home: Path) -> None:
        assert rt.has_zen_auth() is False

    def test_opencode_go_true(self, isolated_home: Path) -> None:
        _write_auth_json(isolated_home, {"opencode-go": {"type": "api", "key": "sk-go"}})
        assert rt.has_zen_auth() is True


# ═════════════════════════════════════════════════════════════════════════
# build_overlay
# ═════════════════════════════════════════════════════════════════════════


class TestBuildOverlay:
    def test_single_provider(self) -> None:
        overlay = rt.build_overlay({"openai": 8787})
        providers = overlay["provider"]
        assert providers["openai"]["options"]["baseURL"] == "http://127.0.0.1:8787/v1"

    def test_multiple_providers(self) -> None:
        overlay = rt.build_overlay({"anthropic": 8787, "openai": 8788, "deepseek": 8789})
        providers = overlay["provider"]
        assert providers["anthropic"]["options"]["baseURL"] == "http://127.0.0.1:8787/v1"
        assert providers["openai"]["options"]["baseURL"] == "http://127.0.0.1:8788/v1"
        assert providers["deepseek"]["options"]["baseURL"] == "http://127.0.0.1:8789/v1"

    def test_project_prefix(self) -> None:
        overlay = rt.build_overlay({"openai": 8787}, project="headroom")
        bu = overlay["provider"]["openai"]["options"]["baseURL"]
        assert "/p/headroom" in bu
        # /p/ must appear before /v1
        assert bu.index("/p/") < bu.index("/v1")

    def test_no_apikey(self) -> None:
        overlay = rt.build_overlay({"anthropic": 8787, "openai": 8788})
        for prov in ("anthropic", "openai"):
            assert "apiKey" not in overlay["provider"][prov]["options"]

    def test_empty_portmap(self) -> None:
        overlay = rt.build_overlay({})
        assert overlay == {"provider": {}}


# ═════════════════════════════════════════════════════════════════════════
# build_launch_env
# ═════════════════════════════════════════════════════════════════════════


class TestBuildLaunchEnv:
    def test_sets_opencode_config_content(self) -> None:
        env, display = rt.build_launch_env({"openai": 8787})
        assert "OPENCODE_CONFIG_CONTENT" in env
        overlay = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        assert overlay["provider"]["openai"]["options"]["baseURL"].endswith("/v1")
        assert any("provider.openai" in line for line in display)

    def test_preserves_explicit_environ(self) -> None:
        env, _ = rt.build_launch_env(
            {"openai": 8787}, environ={"MY_VAR": "my_value"}
        )
        assert env["MY_VAR"] == "my_value"
        assert "OPENCODE_CONFIG_CONTENT" in env


# ═════════════════════════════════════════════════════════════════════════
# proxy_base_url
# ═════════════════════════════════════════════════════════════════════════


class TestProxyBaseUrl:
    def test_default_port(self) -> None:
        assert rt.proxy_base_url(8787) == "http://127.0.0.1:8787/v1"

    def test_custom_port(self) -> None:
        assert rt.proxy_base_url(9999) == "http://127.0.0.1:9999/v1"
