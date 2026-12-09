"""Read-only, advisory duplicate MCP bindings in one explicitly selected profile.

No env expansion, process lookup, network calls or edits. Accept the active
profile materialized by the caller, not a combination of different agent scopes.
"""
import argparse
import json
from pathlib import Path
import re
import sys

_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\Z")
_MAX_BYTES = 1024 * 1024
_TRANSPORTS = {"stdio", "http", "sse", "streamable-http"}


def _unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _binding(block):
    if not isinstance(block, dict) or block.get("enabled") is False or block.get("disabled") is True:
        return None
    local, remote = block.get("command"), block.get("url")
    # Refuse ambiguous shapes; do not make unsupported selections on behalf of
    # a harness. Compare all remaining fields, including auth, scope and cwd.
    if bool(local) == bool(remote):
        return None
    address = local or remote
    if not isinstance(address, str) or not address.strip():
        return None
    transport = block.get("type", "stdio" if local else "http")
    if not isinstance(transport, str) or transport not in _TRANSPORTS or (transport == "stdio") != bool(local):
        return None
    data = {k: v for k, v in block.items() if k != "//"}
    data["type"] = transport
    try:
        # Keep the canonical value ephemeral. No args, URLs, env, or config
        # fingerprints are emitted, even if a credential has low entropy.
        signature = json.dumps(data, sort_keys=True, ensure_ascii=True,
                               separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return None
    return transport, signature


def find_overlaps(config, *, source: str) -> dict:
    """Pure advisory scan of a parsed JSON or TOML profile."""
    if source not in ("json", "toml") or not isinstance(config, dict):
        raise ValueError("invalid format")
    names = ("mcpServers", "servers") if source == "json" else ("mcp_servers",)
    sections = [key for key in names if key in config]
    if len(sections) > 1 or (sections and not isinstance(config[sections[0]], dict)):
        raise ValueError("ambiguous section")
    servers = config[sections[0]] if sections else {}
    bindings = {}
    skipped = 0
    for name, block in servers.items():
        key = _binding(block) if isinstance(name, str) and _ALIAS.fullmatch(name) else None
        if key is None:
            skipped += 1
            continue
        bindings.setdefault(key, []).append(name)
    groups = [{"transport": transport, "aliases": sorted(aliases)}
              for (transport, _), aliases in bindings.items() if len(aliases) > 1]
    return {"v": 1, "checked": len(servers) - skipped, "skipped": skipped,
            "groups": sorted(groups, key=lambda group: (group["transport"], group["aliases"]))}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Сверить точные совпадения MCP в одном выбранном профиле.")
    parser.add_argument("profile", type=Path, help="явный локальный профиль (.json или .toml)")
    args = parser.parse_args(argv)
    try:
        source = args.profile.suffix.lower().removeprefix(".")
        if source not in ("json", "toml") or not args.profile.is_file():
            raise ValueError("unsupported file")
        with args.profile.open("rb") as file:
            data = file.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise ValueError("oversized file")
        text = data.decode("utf-8-sig")
        if source == "json":
            config = json.loads(text, object_pairs_hook=_unique_pairs)
        else:
            try:
                import tomllib
            except ImportError:
                print("Для диагностики выбранного профиля TOML нужен Python 3.11 или новее.", file=sys.stderr)
                return 2
            config = tomllib.loads(text)
        report = find_overlaps(config, source=source)
    except (OSError, ValueError, RecursionError):
        # A parser exception can quote a credential; report only a fixed hint.
        print("Профиль MCP не прочитан: ожидается один корректный раздел серверов JSON/TOML.",
              file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
