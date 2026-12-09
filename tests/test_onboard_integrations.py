"""Offline onboarding contracts; never contact a server or launch an agent."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "onboard_integrations.py"


def launch(tmp_path, *args, extra=None):
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--workdir", str(tmp_path), "--json", *args],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
             "PYTHONIOENCODING": "utf-8", **(extra or {})},
        capture_output=True, check=False, timeout=10,
    )


def test_fresh_profile_is_local_only(tmp_path):
    r = launch(tmp_path)
    assert r.returncode == 0 and not r.stderr
    result = json.loads(r.stdout)
    assert result["integrations"] == dict(central="not_configured", data="not_configured", ops="not_configured")
    mcp = json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]
    assert mcp["onec-code"]["type"] == "stdio"
    assert not {"onec-data", "onec-ops", "onec-code-local"} & mcp.keys()
    assert not (tmp_path / ".codex").exists()


def test_env_alone_does_not_opt_in_or_leak(tmp_path):
    r = launch(tmp_path, extra={"ONEC_MCP_MODE": "auto",
               "ONEC_MCP_URL": "https://private.example.test/mcp", "ONEC_MCP_TOKEN": "synthetic-token"})
    assert r.returncode == 0
    assert b"private.example" not in r.stdout + r.stderr
    assert b"synthetic-token" not in r.stdout + r.stderr
    assert json.loads(r.stdout)["integrations"]["central"] == "configured_unchecked"
    assert json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]["onec-code"]["type"] == "stdio"


def test_only_selected_group_asks_and_sets_placeholders(tmp_path):
    r = launch(tmp_path, "--enable", "central")
    result = json.loads(r.stdout)
    assert r.returncode == 0 and result["integrations"]["central"] == "needs_configuration"
    assert result["questions"].keys() == {"central"}
    r = launch(tmp_path, "--enable", "central",
               extra={"ONEC_MCP_URL": "https://private.example.test/mcp", "ONEC_MCP_TOKEN": "synthetic-token"})
    assert r.returncode == 0
    output = (tmp_path / ".mcp.json").read_text()
    assert "$"+"{ONEC_MCP_URL}" in output and "$"+"{ONEC_MCP_TOKEN}" in output
    assert "private.example" not in output and "synthetic-token" not in output
    assert json.loads(r.stdout)["integrations"]["central"] == "enabled_unchecked"


@pytest.mark.parametrize("bad", [
    "https://user:password@private.example.test/mcp", "https://private.example.test:abc/mcp",
    "https://private.example.test/mcp?token=inline-value", "https://private.example.test/mcp#fragment",
    "https://private.example.test/mcp\nextra", "https://private.example.test\\@other.example.test/",
    "file:///tmp/x", "http://private.example.test/mcp",
])
def test_bad_endpoint_never_changes_local_config(tmp_path, bad):
    r = launch(tmp_path, "--enable", "central",
               extra={"ONEC_MCP_URL": bad, "ONEC_MCP_TOKEN": "synthetic-token"})
    assert r.returncode == 0 and not r.stderr
    report = json.loads(r.stdout)
    assert report["integrations"]["central"] == "invalid_config"
    assert report["questions"].keys() == {"central"}
    assert "synthetic-token" not in r.stdout.decode()
    assert json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]["onec-code"]["type"] == "stdio"


def test_keeps_existing_custom_and_configured_groups(tmp_path):
    path = tmp_path / ".mcp.json"
    old = {"mcpServers": {"custom": {"type": "http", "url": "https://private.example.test/mcp"},
                          "onec-ops": {"type": "stdio", "command": "existing-ops"}}}
    path.write_text(json.dumps(old))
    r = launch(tmp_path, "--decline", "data")
    result = json.loads(r.stdout)
    assert r.returncode == 0
    assert result["integrations"]["ops"] == "previously_configured_unchecked"
    assert result["integrations"]["data"] == "declined"
    assert b"private.example" not in r.stdout + r.stderr
    current = json.loads(path.read_text())["mcpServers"]
    assert all(current[key] == value for key, value in old["mcpServers"].items())


def module():
    spec = importlib.util.spec_from_file_location("onboard_integrations_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        spec.loader.exec_module(m)
        return m
    finally:
        sys.path.pop(0)


def test_local_detection_and_one_menu_offline(tmp_path, monkeypatch):
    m = module()
    monkeypatch.setattr(m.shutil, "which", lambda n: str(tmp_path / n) if n in {"claude", "codex", "1cedt"} else None)
    root = tmp_path / "synthetic-platform"
    root.mkdir()
    monkeypatch.setattr(m.detect_tools, "find_platform", lambda: root)
    result = m.inventory({})
    assert {k: result[k] for k in ("claude", "codex", "edt", "platform_1c")} == {
        "claude": "installed", "codex": "installed", "edt": "installed", "platform_1c": "installed"
    }
    prompts = []
    assert m.menu(lambda prompt: prompts.append(prompt) or "") == set()
    assert len(prompts) == 1
    assert m.menu(lambda prompt: "central java-use") == {"central", "java-use"}


def test_tcp_probe_must_be_named_and_never_uses_credentials(tmp_path, monkeypatch, capsys):
    m = module()
    monkeypatch.setenv("ONEC_MCP_URL", "https://private.example.test/mcp")
    monkeypatch.setenv("ONEC_MCP_TOKEN", "synthetic-token")
    seen = []
    def unavailable(address, *, timeout):
        seen.append((address, timeout))
        raise OSError("private.example.test")
    monkeypatch.setattr(m.socket, "create_connection", unavailable)
    assert m.main(["--workdir", str(tmp_path), "--enable", "central", "--json"]) == 0
    assert not seen
    first = json.loads(capsys.readouterr().out)
    assert first["integrations"]["central"] == "enabled_unchecked"
    assert m.main(["--workdir", str(tmp_path), "--enable", "central", "--probe-central", "--json"]) == 0
    report = capsys.readouterr().out
    assert seen == [(("private.example.test", 443), 1.5)]
    assert "private.example" not in report and "synthetic-token" not in report
    assert json.loads(report)["integrations"]["central"] == "unreachable"


def test_pristine_shipped_profile_does_not_activate_env_groups(tmp_path):
    (tmp_path / ".mcp.json").write_bytes((ROOT / "core/mcp/servers.json").read_bytes())
    r = launch(tmp_path, extra={"ZABBIX_URL": "https://private.example.test/zabbix",
                               "ZABBIX_TOKEN": "synthetic-token"})
    assert r.returncode == 0 and not r.stderr
    assert json.loads(r.stdout)["integrations"]["ops"] == "configured_unchecked"
    assert "onec-ops" not in json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX entry point")
def test_shell_bootstrap_from_empty_selection_runs_actual_entrypoint(tmp_path):
    import shutil
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash unavailable")
    home, work, tools = [tmp_path / name for name in ("onboard-home", "work", "tools")]
    for item in (home, work, tools):
        item.mkdir()
    for name in ("claude", "codex", "java", "1cedt"):
        path = tools / name
        path.write_text("#!/bin/sh\nexit 99\n")
        path.chmod(0o755)
    (tools / "python3").symlink_to(sys.executable)
    r = subprocess.run(
        [bash, str(ROOT / "onboard/onboard.sh"), "--workdir", str(work)],
        cwd=work, env={"PATH": os.pathsep.join((str(tools), "/bin", "/usr/bin")),
                       "HOME": str(home), "USERPROFILE": str(home), "PYTHONDONTWRITEBYTECODE": "1",
                       "ONEC_MCP_URL": "https://private.example.test/mcp", "ONEC_MCP_TOKEN": "synthetic-token"},
        stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False,
    )
    assert r.returncode == 0, r.stderr.decode()
    assert b"private.example" not in r.stdout + r.stderr
    text = r.stdout.decode()
    assert "claude: найдено локально" in text and "codex: найдено локально" in text
    assert "Коды через пробел" not in text and "Готовность целевого каталога" in text
    assert "codex MCP: не подключено" in text
    assert "claude MCP: настроено, запуск не проверен" in text
    assert "git-hooks: не выбрано" in text
    assert "Склонируй" not in text and "токен push" not in text
    assert "second_opinion.py status" not in text
    assert (work / "AGENTS.md").exists() and (work / "CLAUDE.md").exists()
    assert (home / ".claude/skills/1c-dev/SKILL.md").exists()
    assert (work / ".agents/skills/1c-dev/SKILL.md").exists()
    servers = json.loads((work / ".mcp.json").read_text())["mcpServers"]
    assert set(servers) == {"onec-code"}
    assert not (home / ".codex").exists()
    claude_skill = home / ".claude/skills/1c-dev/SKILL.md"
    codex_skill = work / ".agents/skills/1c-dev/SKILL.md"
    claude_skill.write_text("custom Claude skill")
    codex_skill.write_text("custom Codex skill")
    import shutil
    shutil.rmtree(work / ".agents/skills/1c-metadata")
    (work / "AGENTS.md").write_text("local Codex rules")
    (work / "CLAUDE.md").write_text("local Claude rules")
    follow = subprocess.run(r.args, cwd=work, env={"PATH": os.pathsep.join((str(tools), "/bin", "/usr/bin")),
                            "HOME": str(home), "USERPROFILE": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False)
    assert follow.returncode == 0, follow.stderr.decode()
    assert (work / "AGENTS.md").read_text() == "local Codex rules"
    assert (work / "CLAUDE.md").read_text() == "local Claude rules"
    assert claude_skill.read_text() == "custom Claude skill"
    assert codex_skill.read_text() == "custom Codex skill"
    assert (work / ".agents/skills/1c-metadata/SKILL.md").exists()


def test_explicit_central_does_not_replace_custom_local_config(tmp_path):
    path = tmp_path / ".mcp.json"
    old = {"mcpServers": {"onec-code": {"type": "stdio", "command": "custom-local"},
                          "onec-code-local": {"type": "stdio", "command": "custom-alias"}}}
    path.write_text(json.dumps(old))
    r = launch(tmp_path, "--enable", "central", extra={
        "ONEC_MCP_URL": "https://private.example.test/mcp", "ONEC_MCP_TOKEN": "synthetic-token"})
    assert r.returncode == 0 and not r.stderr
    assert json.loads(r.stdout)["integrations"]["central"] == "existing_profile_conflict"
    assert json.loads(path.read_text()) == old


def test_java_home_only_conveys_java_to_bsl_bridge(tmp_path, monkeypatch):
    m = module()
    monkeypatch.setattr(m.shutil, "which", lambda n: None)
    root = tmp_path / "jdk"
    java = root / "bin" / ("java.exe" if os.name == "nt" else "java")
    java.parent.mkdir(parents=True)
    java.touch()
    jar, bridge = (tmp_path / "server.jar", tmp_path / "bridge.py")
    jar.touch()
    bridge.touch()
    m.setup(tmp_path, {"java-use"}, set(), {"JAVA_HOME": str(root), "BSL_JAR": str(jar),
                                            "BSL_LS_MCP": str(bridge)})
    block = json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]["bsl-ls"]
    assert block["env"]["JAVA"].endswith("/bin/" + java.name)


def test_java_use_updates_only_stock_bsl_profile_in_mixed_project(tmp_path, monkeypatch):
    m = module()
    monkeypatch.setattr(m.shutil, "which", lambda n: None)
    root = tmp_path / "jdk"
    java = root / "bin" / ("java.exe" if os.name == "nt" else "java")
    java.parent.mkdir(parents=True)
    java.touch()
    jar, bridge = (tmp_path / "server.jar", tmp_path / "bridge.py")
    jar.touch()
    bridge.touch()
    canonical = json.loads((ROOT / "core/mcp/servers.json").read_text())["mcpServers"]
    other = {"type": "stdio", "command": "custom"}
    profile = tmp_path / ".mcp.json"
    profile.write_text(json.dumps({"mcpServers": {"bsl-ls": canonical["bsl-ls"], "custom": other}}))
    m.setup(tmp_path, {"java-use"}, set(), {"JAVA_HOME": str(root), "BSL_JAR": str(jar),
                                            "BSL_LS_MCP": str(bridge)})
    blocks = json.loads(profile.read_text())["mcpServers"]
    assert blocks["custom"] == other
    assert blocks["bsl-ls"]["env"]["JAVA"] == java.as_posix()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX terminal entry point")
@pytest.mark.parametrize(("typed", "flags", "expected"), [
    ("yes", (), "on"),
    ("no", (), "off"),
    ("", ("--non-interactive",), None),
])
def test_shell_bootstrap_offers_mentor_in_project_terminal(tmp_path, typed, flags, expected):
    import pty
    import shutil

    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash unavailable")
    home, work, tools = [tmp_path / name for name in ("mentor-home", "work", "tools")]
    for item in (home, work, tools):
        item.mkdir()
    (tools / "python3").symlink_to(sys.executable)
    state = home / "mentor-state.json"
    env = {"PATH": os.pathsep.join((str(tools), "/bin", "/usr/bin")),
           "HOME": str(home), "USERPROFILE": str(home), "PYTHONDONTWRITEBYTECODE": "1",
           "AI_MENTOR_STATE": str(state)}
    args = [bash, str(ROOT / "onboard/onboard.sh"), "--workdir", str(work), "--no-codex", *flags]

    def boot(answer):
        master, slave = pty.openpty()
        try:
            if answer is not None:
                os.write(master, (answer + "\n").encode())
            return subprocess.run(args, cwd=work, env=env, stdin=slave, capture_output=True,
                                  timeout=15, check=False)
        finally:
            os.close(slave)
            os.close(master)

    first = boot(typed)
    assert first.returncode == 0, first.stderr.decode()
    prompt = "Включить наставника по работе с ИИ"
    if expected is None:
        assert prompt not in first.stdout.decode()
        assert not state.exists()
    else:
        assert first.stdout.decode().count(prompt) == 1
        assert json.loads(state.read_text())["mode"] == expected
        saved = state.read_bytes()
        repeat = boot(None)
        assert repeat.returncode == 0 and prompt not in repeat.stdout.decode()
        assert state.read_bytes() == saved


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX entry point")
def test_shell_bootstrap_mentor_handoff_is_explicit_and_never_enables(tmp_path):
    import shutil
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash unavailable")
    home, work, tools = [tmp_path / name for name in ("handoff-home", "work", "tools")]
    for item in (home, work, tools):
        item.mkdir()
    (tools / "python3").symlink_to(sys.executable)
    state = home / "mentor-state.json"
    env = {"PATH": os.pathsep.join((str(tools), "/bin", "/usr/bin")),
           "HOME": str(home), "USERPROFILE": str(home), "PYTHONDONTWRITEBYTECODE": "1",
           "AI_MENTOR_STATE": str(state)}
    args = [bash, str(ROOT / "onboard/onboard.sh"), "--workdir", str(work)]
    def boot(*flags):
        return subprocess.run([*args, *flags], cwd=work, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=15, check=True).stdout.decode()
    assert "ВОПРОС ЧЕЛОВЕКУ" not in boot("--with-mentor", "--non-interactive")
    assert not state.exists()
    assert "ВОПРОС ЧЕЛОВЕКУ" not in boot()
    assert not state.exists()
    assert boot("--with-mentor").count("ВОПРОС ЧЕЛОВЕКУ") == 1
    assert json.loads(state.read_text())["mode"] == "off"
