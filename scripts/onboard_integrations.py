# /// script
# dependencies = []
# ///
"""Назначить локальный профиль и сообщить состояние необязательных интеграций."""
from __future__ import annotations

import argparse
import copy
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
from urllib.parse import urlsplit

import detect_tools
import switch_source


ROOT = Path(__file__).resolve().parents[1]
GROUPS = ("central", "data", "ops")
EXTRA = ("java-use", "java-install", "bsl-install", "codex-review", "copilot", "ponytail", "edt", "discipline", "git-hooks")
QUESTIONS = {
    "central": "Где развёрнут центральный onec-code? После выбора задай ONEC_MCP_URL и ONEC_MCP_TOKEN локально.",
    "data": "Какой URL разрешённой тестовой публикации 1С? Задай ONEC_DATA_BASE_URL; учётные данные не отправляй в чат.",
    "ops": "Есть доступный Zabbix или Prometheus? Задай ZABBIX_URL + ZABBIX_TOKEN или PROMETHEUS_URL локально.",
}
STATUS = {
    "not_configured": "не настроено", "configured_unchecked": "параметры есть, не включено; связь не проверена",
    "previously_configured_unchecked": "добавлено ранее, связь не проверена",
    "needs_configuration": "нужно настроить выбранное подключение",
    "existing_profile_conflict": "пользовательский профиль сохранён; согласуй замену отдельно",
    "invalid_config": "некорректный адрес или параметры",
    "enabled_unchecked": "добавлено, связь не проверена", "unreachable": "TCP недоступен, подключение не изменено",
    "tcp_reachable": "TCP доступен, MCP и авторизация не проверены",
    "declined": "пропущено", "installed": "найдено локально", "absent": "не найдено в проверенных местах",
    "not_checked": "не удалось проверить",
}


def network_path(value):
    return str(value or "").startswith(("//", "\\"))


def existing_file(value):
    return bool(value and not network_path(value) and Path(value).is_file())


def java_path(env):
    name = "java.exe" if os.name == "nt" else "java"
    if env.get("JAVA_HOME") and not network_path(env["JAVA_HOME"]):
        path = Path(env["JAVA_HOME"]) / "bin" / name
        if path.is_file():
            return str(path)
    path, _ = detect_tools.find_jdk_java()
    return str(path) if path else None


def inventory(env):
    result = {k: "installed" if shutil.which(k) else "absent" for k in ("git", "uv", "rg", "claude", "codex")}
    result["python"] = "installed"
    try:
        result["java"] = "installed" if java_path(env) else "absent"
    except OSError:
        result["java"] = "not_checked"
    try:
        platform = (existing_file(env.get("ONEC_1CV8_BIN")) or detect_tools.find_platform())
        result["platform_1c"] = "installed" if platform else "absent"
    except OSError:
        result["platform_1c"] = "not_checked"
    try:
        edt = shutil.which("1cedt") or shutil.which("1cedtcli")
        if not edt:
            home = Path.home()
            roots = ([Path(env[k]) / "1C" / "1CE" / "components"
                      for k in ("ProgramFiles", "ProgramFiles(x86)") if env.get(k)]
                     if os.name == "nt" else
                     [home / "1C" / "1CE" / "components", Path("/opt/1C/1CE/components"),
                      Path("/Applications"), home / "Applications"])
            names = ("**/1cedt.exe",) if os.name == "nt" else ("1C*/Contents/MacOS/1cedt", "1cedt", "1cedt-*/1cedt")
            edt = any(exe.is_file() for root in roots for pattern in names for exe in root.glob(pattern))
        result["edt"] = "installed" if edt else "absent"
    except OSError:
        result["edt"] = "not_checked"
    return result


def destination(value):
    """Без секретов в URL; HTTPS вне loopback. Никаких сетевых проверок."""
    if not value or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return None
    try:
        url = urlsplit(value)
        host = url.hostname
        port = url.port
        if not host or url.username is not None or url.password is not None or "?" in value or "#" in value:
            return None
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host, re.I):
                return None
            loopback = host == "localhost"
        if url.scheme == "https" or (url.scheme == "http" and loopback):
            return host, port if port is not None else (443 if url.scheme == "https" else 80)
    except ValueError:
        pass
    return None


def menu(read=input):
    prompt = (
        "Необязательно, Enter — пропустить всё:\n"
        "  java-use — указать существующую Java через JAVA_HOME; java-install — инструкция по установке.\n"
        "    Без Java поиск по коду доступен, BSL-диагностика и справка платформы не работают.\n"
        "    Текущий BSL LS 1.x / нативный MCP: JDK 21+; справка bsl-platform: Java 17+.\n"
        "  bsl-install — скачать свободные инструменты BSL; без JAR диагностики нет.\n"
        "  central — источник кода команды; data — данные тестовой 1С; ops — Zabbix/Prometheus.\n"
        "  edt — отдельное подключение IDE; офлайн-редактирование выгрузок от него не зависит.\n"
        "  codex-review, copilot, ponytail, discipline, git-hooks — дополнительные помощники; базовый режим от них не зависит.\n"
        "Коды через пробел (или Enter): "
    )
    try:
        words = set(read(prompt).split())
    except (EOFError, KeyboardInterrupt):
        return set()
    return words if words <= set(GROUPS + EXTRA) else set()


def group_config(name, env):
    if name == "central":
        fields, secrets = ("ONEC_MCP_URL",), ("ONEC_MCP_TOKEN",)
    elif name == "data":
        fields, secrets = ("ONEC_DATA_BASE_URL",), ()
    else:
        zabbix, prometheus = bool(env.get("ZABBIX_URL") or env.get("ZABBIX_TOKEN")), bool(env.get("PROMETHEUS_URL"))
        fields = (("ZABBIX_URL",) if zabbix else ()) + (("PROMETHEUS_URL",) if prometheus else ())
        secrets = ("ZABBIX_TOKEN",) if zabbix else ()
    endpoints = [destination(env[k]) if env.get(k) else None for k in fields]
    if any(v is None and env.get(k) for k, v in zip(fields, endpoints)):
        return "invalid_config", None
    if not fields or not all(endpoints) or not all(env.get(k, "").strip() for k in secrets):
        return "needs_configuration", None
    return "configured_unchecked", endpoints[0]


def present(name, prior, canonical, env):
    if name == "central":
        server = prior.get("onec-code")
        return isinstance(server, dict) and server.get("type") in {"sse", "http"}
    key = "onec-data" if name == "data" else "onec-ops"
    return key in prior and (prior[key] != canonical[key] or group_config(name, env)[0] == "configured_unchecked")


def setup(workdir, chosen, declined, env, probe=False):
    template = json.loads((ROOT / "core/mcp/servers.json").read_text(encoding="utf-8"))
    canonical = template["mcpServers"]
    target = workdir / ".mcp.json"
    if target.is_symlink():
        raise ValueError("символическая ссылка")
    old = json.loads(target.read_text(encoding="utf-8-sig")) if target.exists() else {}
    if not isinstance(old, dict) or not isinstance(old.get("mcpServers", {}), dict):
        raise ValueError("некорректный профиль")
    prior = {} if old == template else old.get("mcpServers", {})
    servers = copy.deepcopy(prior)
    local = copy.deepcopy(canonical["onec-code"])
    source_setting = env.get("ONEC_SRC_DIR") or Path.home() / "erp-src"
    if network_path(source_setting):
        raise ValueError("сетевой каталог исключён из базовой настройки")
    source = Path(source_setting).expanduser().absolute()
    local["args"][-1] = (source / "onec_mcp.py").as_posix()
    local["env"]["ONEC_SRC_DIR"] = source.as_posix()
    servers.setdefault("onec-code", local)
    # Scope only pristine generic blocks. Keep explicit/custom configuration intact.
    for name in ("onec-data", "onec-ops", "bsl-platform", "bsl-ls", "bsl-ls-native"):
        if name in servers and servers[name] == canonical[name]:
            group = {"onec-data": "data", "onec-ops": "ops"}.get(name)
            if group is None:
                needed = {"bsl-platform": ("BSL_PLATFORM_JAR",), "bsl-ls": ("BSL_JAR", "BSL_LS_MCP"),
                          "bsl-ls-native": ("BSL_JAR",)}[name]
                ready = java_path(env) and all(existing_file(env.get(key)) for key in needed)
                if name == "bsl-platform":
                    ready = (ready and env.get("ONEC_PLATFORM_PATH")
                             and not network_path(env["ONEC_PLATFORM_PATH"])
                             and Path(env["ONEC_PLATFORM_PATH"]).is_dir())
                if ready:
                    continue
            elif present(group, prior, canonical, env):
                continue
            servers.pop(name)
    statuses, questions = {}, {}
    for name in GROUPS:
        state, endpoint = group_config(name, env)
        if name not in chosen:
            statuses[name] = ("previously_configured_unchecked" if present(name, prior, canonical, env)
                              else "declined" if name in declined
                              else state if state != "needs_configuration" else "not_configured")
            continue
        if state != "configured_unchecked":
            statuses[name], questions[name] = state, QUESTIONS[name]
            continue
        if name == "central":
            prior_main = servers["onec-code"]
            prior_alias = servers.get("onec-code-local", local)
            if (prior_main not in (local, canonical["onec-code"], switch_source._central_block())
                    or prior_alias not in (local, canonical["onec-code"])):
                statuses[name] = "existing_profile_conflict"
                continue
        else:
            key = "onec-data" if name == "data" else "onec-ops"
            if key in prior:
                statuses[name] = "previously_configured_unchecked"
                continue
        if name == "central" and probe:
            try:
                with socket.create_connection(endpoint, timeout=1.5):
                    pass
            except OSError:
                statuses[name] = "unreachable"
                continue
            statuses[name] = "tcp_reachable"
        else:
            statuses[name] = "enabled_unchecked"
        if name == "central":
            servers["onec-code"] = switch_source._central_block()
            if switch_source._has_local_clones(env.get("ONEC_SRC_DIR")):
                servers["onec-code-local"] = local
        else:
            key = "onec-data" if name == "data" else "onec-ops"
            block = copy.deepcopy(canonical[key])
            block["args"][-1] = (ROOT / "mcp" / ("onec_data_mcp.py" if name == "data" else "onec_ops_mcp.py")).as_posix()
            servers.setdefault(key, block)
    # Never overwrite a nonstandard block when adding local Java adapters.
    java = java_path(env) if "java-use" in chosen else None
    if java:
        if existing_file(env.get("BSL_JAR")) and existing_file(env.get("BSL_LS_MCP")):
            block = copy.deepcopy(canonical["bsl-ls"])
            block["env"]["JAVA"] = Path(java).as_posix()
            if servers.get("bsl-ls", canonical["bsl-ls"]) == canonical["bsl-ls"]:
                servers["bsl-ls"] = block
        if (existing_file(env.get("BSL_PLATFORM_JAR")) and env.get("ONEC_PLATFORM_PATH")
                and not network_path(env["ONEC_PLATFORM_PATH"]) and Path(env["ONEC_PLATFORM_PATH"]).is_dir()):
            block = copy.deepcopy(canonical["bsl-platform"])
            block["command"] = Path(java).as_posix()
            if servers.get("bsl-platform", canonical["bsl-platform"]) == canonical["bsl-platform"]:
                servers["bsl-platform"] = block
    profile = {**old, "mcpServers": servers}
    if profile != old:
        fd, tmp = tempfile.mkstemp(prefix=".mcp-onboard-", dir=workdir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(json.dumps(profile, ensure_ascii=False, indent=2) + "\n")
            os.replace(tmp, target)
        finally:
            Path(tmp).unlink(missing_ok=True)
    return statuses, questions


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workdir", required=True, type=Path)
    p.add_argument("--enable", action="append", default=[], choices=GROUPS + EXTRA)
    p.add_argument("--decline", action="append", default=[], choices=GROUPS)
    p.add_argument("--probe-central", action="store_true", help="явная TCP-проба только выбранного центрального MCP")
    p.add_argument("--json", action="store_true")
    p.add_argument("--menu-only", action="store_true")
    a = p.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if a.menu_only:
        for option in sorted(menu(lambda prompt: input(prompt) if sys.stdout.isatty() else _read_menu(prompt))):
            print(option)
        return 0
    chosen, declined = set(a.enable), set(a.decline)
    if {"java-use", "java-install"} <= chosen:
        p.error("выбери одно: использовать имеющуюся Java или получить инструкцию установки")
    if chosen & declined or (a.probe_central and "central" not in chosen):
        p.error("нельзя выбрать и пропустить одну возможность; --probe-central требует --enable central")
    try:
        statuses, questions = setup(a.workdir, chosen, declined, os.environ, a.probe_central)
    except (OSError, ValueError):
        print("Профиль MCP не обновлён: проверь файл .mcp.json и права каталога.", file=sys.stderr)
        return 2
    tools = inventory(os.environ)
    if a.json:
        print(json.dumps({"tools": tools, "integrations": statuses, "questions": questions}, ensure_ascii=False))
    else:
        print("Локальная инвентаризация: " + "; ".join(f"{k}: {STATUS[v]}" for k, v in tools.items()))
        print("Необязательные подключения: " + "; ".join(f"{k}: {STATUS[v]}" for k, v in statuses.items()))
        for question in questions.values():
            print(question)
        if "java-install" in chosen:
            print("Java: выбери подходящий JDK в https://adoptium.net/temurin/releases/ и после установки задай JAVA_HOME. Установка не запускалась.")
        if "java-use" in chosen:
            print("Java: существующая найдена. Для BSL проверь совместимость JAR и Java." if tools["java"] == "installed"
                  else "Java: укажи существующий JDK через JAVA_HOME. Без Java доступны локальный поиск и чтение кода.")
        if "edt" in chosen:
            print("EDT MCP: включи плагин в разрешённой IDE и уточни локальный адрес; токен остаётся там, не в чате (docs/EDT_SETUP.md).")
        print("Codex: правила и скиллы проекта; MCP требует отдельного подтверждения в клиенте. Автоматической регистрации нет.")
    return 0


def _read_menu(prompt):
    print(prompt, file=sys.stderr, end="", flush=True)
    return input()


if __name__ == "__main__":
    sys.exit(main())
