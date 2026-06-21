"""OpenCode provider runtime.

Per-provider upstream routing via port-map overlay.  Zero disk mutation,
zero dependencies — overlay JSON is produced by stdlib ``json.dumps`` and
cleaned up by process exit.

Provider routing strategy
-------------------------
OpenCode supports 75+ providers in three categories:

  **Direct-call providers** — routable via Headroom.
  The user's machine makes API calls directly to the provider. Each
  provider is assigned its own proxy port (and its own upstream target)
  so providers with different API hosts work simultaneously.

  **User-configured custom providers** — dynamically discovered.
  Providers explicitly configured in the user's ``opencode.json`` are
  auto-detected and assigned ports alongside the standard providers.

  **OpenCode-managed providers** — routed via dedicated proxy.
  Zen (``opencode``) and Go (``opencode-go``) are treated as separate
  direct-call providers with their own upstreams at ``opencode.ai/zen/v1``
  and ``opencode.ai/zen/go/v1`` respectively.

  **Providers that cannot be routed.**
  ``github-copilot`` and ``gitlab`` use OAuth to their respective
  hosts — they cannot be re-pointed to a local proxy.

Port assignment is handled in ``wrap.py`` which groups providers by
upstream URL and assigns one port per unique upstream.  The overlay
routes each provider to its dedicated port.

The overlay does **not** set ``apiKey`` — OpenCode resolves keys from
``auth.json``, environment variables, and lower-precedence config files.

Per-project attribution uses a ``/p/<name>`` path prefix inserted *before*
the ``/v1`` path segment so the proxy's ``split_project_path`` can strip it:

  ``http://127.0.0.1:{port}/p/headroom/v1`` → ``.../p/headroom/v1/messages``
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit


# ---------------------------------------------------------------------------
# Known upstream defaults for standard providers.
# Providers not listed here are looked up from opencode.json or auth.json.
# ---------------------------------------------------------------------------

_KNOWN_UPSTREAMS: dict[str, str] = {
    "anthropic": "https://api.anthropic.com/v1",
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com",
    "google": "https://generativelanguage.googleapis.com/v1beta",
    "opencode": "https://opencode.ai/zen/v1",
    "opencode-go": "https://opencode.ai/zen/go/v1",
    "groq": "https://api.groq.com/openai/v1",
    "together": "https://api.together.xyz/v1",
    "fireworks": "https://api.fireworks.ai/v1",
    "xai": "https://api.x.ai/v1",
    "perplexity": "https://api.perplexity.ai",
    "cerebras": "https://api.cerebras.ai/v1",
    "mistral": "https://api.mistral.ai/v1",
    "cohere": "https://api.cohere.ai/v1",
}


# ---------------------------------------------------------------------------
# JSONC comment stripper (stdlib only — no commentjson dependency)
# ---------------------------------------------------------------------------

_JSONC_LINE_COMMENT = re.compile(r"//.*$", re.MULTILINE)
_JSONC_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_JSONC_STRING = re.compile(r'"(?:\\.|[^"\\])*"', re.DOTALL)


def _strip_jsonc_comments(text: str) -> str:
    """Remove ``//`` and ``/* */`` style comments from *text*.

    String literals are preserved — comments inside strings are left alone.
    Handles escape sequences (``\"``, ``\\``) correctly.
    """
    strings: dict[str, str] = {}
    counter = 0

    def _replace(m: re.Match[str]) -> str:
        nonlocal counter
        placeholder = f"\x00JSONC_S{counter}\x00"
        strings[placeholder] = m.group(0)
        counter += 1
        return placeholder

    text = _JSONC_STRING.sub(_replace, text)

    text = _JSONC_LINE_COMMENT.sub("", text)
    text = _JSONC_BLOCK_COMMENT.sub("", text)

    for placeholder, original in strings.items():
        text = text.replace(placeholder, original)

    return text


# ---------------------------------------------------------------------------
# Provider discovery & upstream mapping
# ---------------------------------------------------------------------------

_USER_CONFIG_PATHS = [
    Path("opencode.json"),
    Path("opencode.jsonc"),
    Path.home() / ".config" / "opencode" / "opencode.json",
    Path.home() / ".config" / "opencode" / "opencode.jsonc",
]


def build_provider_upstream_map() -> dict[str, str]:
    """Return ``{provider_name: upstream_url}`` for every provider the user
    has configured or authenticated.

    Combines three sources (highest precedence first):

    1. **User-configured providers** from ``opencode.json`` — the
       provider's ``options.baseURL`` is used verbatim.
    2. **Authenticated providers** from ``auth.json`` — the known
       upstream default is used.
    3. **Known upstream defaults** — standard providers with known
       endpoints.

    Providers that cannot be routed (``github-copilot``, ``gitlab``)
    are excluded.
    """
    upstreams: dict[str, str] = {}

    # ---- 1. User-configured providers (opencode.json) ----
    for candidate in _USER_CONFIG_PATHS:
        p = candidate.expanduser().resolve()
        if not p.exists():
            continue
        try:
            raw = p.read_text(encoding="utf-8")
            clean = _strip_jsonc_comments(raw)
            cfg = json.loads(clean)
        except (json.JSONDecodeError, OSError):
            continue

        providers = cfg.get("provider")
        if isinstance(providers, dict):
            for name, prov in providers.items():
                if not isinstance(prov, dict):
                    continue
                bu = prov.get("options", {}).get("baseURL")
                # Filter out localhost baseURLs left behind by prior installs.
                if isinstance(bu, str) and bu and not bu.startswith(("http://127.0.0.1", "http://localhost")):
                    upstreams[name] = bu
        # First-found config wins — do not check subsequent paths.
        break

    # ---- 2. Authenticated providers (auth.json) ----
    auth_path = Path.home() / ".local" / "share" / "opencode" / "auth.json"
    if auth_path.exists():
        try:
            auth = json.loads(auth_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            auth = {}

        for name, entry in auth.items():
            if not isinstance(entry, dict):
                continue
            if entry.get("type") != "api":
                continue
            if name in upstreams:
                continue
            default = _KNOWN_UPSTREAMS.get(name)
            if default is not None:
                upstreams[name] = default
            # Providers without a known upstream are silently skipped.
            # The user can add them via opencode.json with a baseURL or
            # contribute upstream defaults to _KNOWN_UPSTREAMS.

    return upstreams


def has_zen_auth() -> bool:
    """Return ``True`` if the user has an ``opencode`` or ``opencode-go``
    API key in ``auth.json`` (i.e. a Zen/Go subscription).

    Convenience wrapper — ``build_provider_upstream_map()`` is the
    primary API.  This function remains for install.py compatibility.

    TODO: remove when install.py switches to build_provider_upstream_map().
    """
    auth_path = Path.home() / ".local" / "share" / "opencode" / "auth.json"
    if not auth_path.exists():
        return False
    try:
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    for key in ("opencode", "opencode-go"):
        entry = auth.get(key)
        if isinstance(entry, dict) and entry.get("type") == "api":
            return True
    return False


def discover_user_providers() -> dict[str, dict]:
    """Find all user-configured providers by reading ``opencode.json``.

    Checks the project root first, then the global config directory.
    Returns ``{provider_name: {"options": {}}, ...}`` for
    every provider found in the config, or ``{}`` if no config exists
    (or the config is unparseable).

    Convenience wrapper — ``build_provider_upstream_map()`` is the
    primary API for v2.  This function remains for install.py compatibility.
    """
    for candidate in _USER_CONFIG_PATHS:
        p = candidate.expanduser().resolve()
        if not p.exists():
            continue
        try:
            raw = p.read_text(encoding="utf-8")
            clean = _strip_jsonc_comments(raw)
            cfg = json.loads(clean)
        except (json.JSONDecodeError, OSError):
            continue

        provs = cfg.get("provider")
        if not isinstance(provs, dict):
            return {}
        return {n: {"options": {}} for n in provs if isinstance(provs[n], dict)}

    return {}


# ---------------------------------------------------------------------------
# URL construction helpers
# ---------------------------------------------------------------------------

def _provider_base_url(port: int, project: str | None = None) -> str:
    """Build a ``http://127.0.0.1:{port}/v1[/p/{project}]`` URL."""
    parts = urlsplit(f"http://127.0.0.1:{port}/v1")
    if project:
        try:
            from headroom.proxy.savings_tracker import sanitize_project_name

            name = sanitize_project_name(project)
        except ImportError:
            name = project  # fallback: use unsanitised name
        if name is not None:
            prefixed = f"/p/{quote(name, safe='')}{parts.path}"
            return urlunsplit(parts._replace(path=prefixed.rstrip("/")))
    return urlunsplit(parts)


def proxy_base_url(port: int) -> str:
    """Return ``http://127.0.0.1:{port}/v1`` — convenience for install.py."""
    return _provider_base_url(port)


# ---------------------------------------------------------------------------
# Overlay construction (v2: per-provider port assignment)
# ---------------------------------------------------------------------------


def build_overlay(
    port_map: dict[str, int],
    project: str | None = None,
) -> dict:
    """Return an opencode config overlay routing each provider to its port.

    Parameters
    ----------
    port_map:
        ``{provider_name: port}`` mapping.  Each provider is assigned
        a dedicated port.  Providers in the same upstream group share
        the same port (one proxy instance handles them all).
    project:
        If given, the ``/p/<name>`` prefix is inserted *before* ``/v1``.

    Does **not** set ``apiKey`` on any provider.
    """
    providers: dict[str, dict] = {}
    for prov_name, port in sorted(port_map.items()):
        url = _provider_base_url(port, project=project)
        providers[prov_name] = {"options": {"baseURL": url}}
    # If no providers were mapped, return an empty overlay — the caller
    # should detect this and abort or warn before launching opencode.
    return {"provider": providers}


def build_launch_env(
    port_map: dict[str, int],
    environ: Mapping[str, str] | None = None,
    project: str | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Return ``(env_dict, display_lines)`` for subprocess launch.

    Sets ``OPENCODE_CONFIG_CONTENT`` to a JSON overlay that routes
    each provider to its dedicated proxy port.
    """
    env = dict(environ or os.environ)
    overlay = build_overlay(port_map, project=project)
    content = json.dumps(overlay, separators=(",", ":"))
    env["OPENCODE_CONFIG_CONTENT"] = content

    display: list[str] = [
        f"OPENCODE_CONFIG_CONTENT=<{len(content)} bytes>",
    ]
    for name in sorted(overlay.get("provider", {})):
        bu = overlay["provider"][name].get("options", {}).get("baseURL", "—")
        display.append(f"  provider.{name}.options.baseURL = {bu}")

    return env, display
