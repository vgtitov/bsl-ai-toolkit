# DISCIPLINE_ALLOW_TEST_EDIT: новый red-набор TDD для doctor.py
"""TDD для doctor.py — чистые хелперы: подстановка ${ENV} и план проверки MCP-сервера по типу."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "doctor", Path(__file__).parent.parent / "scripts" / "doctor.py")
doctor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(doctor)


# DISCIPLINE_ALLOW_TEST_EDIT: новые тесты — защита от опасных действий и текст по 401
# ---------- защита от опасных действий (виснут батч-прогоны ступени 2) ----------

def _platform(monkeypatch, tmp_path, conf_text=None):
    """Подсунуть doctor'у каталог «установленной платформы» с conf.cfg или без него."""
    root = tmp_path / "1cv8" / "8.3.27.2214"
    root.mkdir(parents=True)
    if conf_text is not None:
        conf = tmp_path / "1cv8" / "conf"
        conf.mkdir()
        (conf / "conf.cfg").write_text(conf_text, encoding="utf-8")

    import sys
    import types
    fake = types.ModuleType("detect_tools")
    fake.find_platform = lambda: root
    monkeypatch.setitem(sys.modules, "detect_tools", fake)


def test_unsafe_protection_warns_without_mask(monkeypatch, tmp_path):
    _platform(monkeypatch, tmp_path, conf_text="SystemLanguage=RU\n")
    res = doctor.check_unsafe_action_protection()
    assert len(res) == 1
    status, name, detail = res[0]
    assert status == doctor.WARN                       # мягко: флаг мог быть снят у пользователя
    assert "setup-actions-required" in detail          # человеку сказано, куда идти


def test_unsafe_protection_ok_with_mask(monkeypatch, tmp_path):
    # Маска — регулярное выражение: именно такой вид платформа и применяет.
    _platform(monkeypatch, tmp_path,
              conf_text="SystemLanguage=RU\nDisableUnsafeActionProtection=.*Test.*\n")
    assert doctor.check_unsafe_action_protection()[0][0] == doctor.OK


def test_unsafe_protection_warns_on_glob_mask(monkeypatch, tmp_path):
    # `*Test*` как регулярное выражение невалиден, платформа его игнорирует — и зелёный
    # доктор тут обманывал бы: человек уверен, что защита снята, а окно ждёт его.
    _platform(monkeypatch, tmp_path,
              conf_text="SystemLanguage=RU\nDisableUnsafeActionProtection=*Test*\n")
    status, _, detail = doctor.check_unsafe_action_protection()[0]
    assert status == doctor.WARN
    assert "*Test*" in detail


def test_unsafe_protection_warns_when_conf_missing(monkeypatch, tmp_path):
    _platform(monkeypatch, tmp_path, conf_text=None)   # conf.cfg вообще нет
    assert doctor.check_unsafe_action_protection()[0][0] == doctor.WARN


def test_unsafe_protection_silent_without_platform(monkeypatch):
    import sys
    import types
    fake = types.ModuleType("detect_tools")
    fake.find_platform = lambda: None
    monkeypatch.setitem(sys.modules, "detect_tools", fake)
    assert doctor.check_unsafe_action_protection() == []   # платформы нет — вопрос не стоит


# ---------- resolve_env ----------

def test_resolve_plain():
    assert doctor.resolve_env("http://127.0.0.1:8765/mcp", {}) == "http://127.0.0.1:8765/mcp"


def test_resolve_var():
    assert doctor.resolve_env("${FOO}", {"FOO": "bar"}) == "bar"


def test_resolve_missing_is_empty():
    assert doctor.resolve_env("${MISSING}", {}) == ""


def test_resolve_default_when_missing():
    assert doctor.resolve_env("${MISSING:-def}", {}) == "def"


def test_resolve_default_ignored_when_set():
    assert doctor.resolve_env("${X:-def}", {"X": "real"}) == "real"


def test_resolve_mixed():
    assert doctor.resolve_env("${A}/x/${B:-y}", {"A": "p"}) == "p/x/y"


def test_env_refs():
    assert doctor.env_refs("Bearer ${TOK}") == ["TOK"]
    assert set(doctor.env_refs("${A}/${B:-z}")) == {"A", "B"}
    assert doctor.env_refs("нет переменных") == []


# ---------- plan_for_server ----------

def test_plan_http():
    p = doctor.plan_for_server("edt", {"type": "http", "url": "http://127.0.0.1:8765/mcp"}, {})
    assert p["kind"] == "http"
    assert p["target"] == "http://127.0.0.1:8765/mcp"


def test_plan_sse_collects_env():
    spec = {"type": "sse", "url": "${ONEC_MCP_URL}",
            "headers": {"Authorization": "Bearer ${ONEC_MCP_TOKEN}"}}
    p = doctor.plan_for_server("onec-code", spec, {"ONEC_MCP_URL": "https://c/mcp", "ONEC_MCP_TOKEN": "t"})
    assert p["kind"] == "sse"
    assert p["target"] == "https://c/mcp"
    assert set(p["needs_env"]) == {"ONEC_MCP_URL", "ONEC_MCP_TOKEN"}


def test_plan_stdio_file_from_args():
    spec = {"type": "stdio", "command": "uv", "args": ["run", "--quiet", "${BSL_LS_MCP}"]}
    p = doctor.plan_for_server("bsl-ls", spec, {"BSL_LS_MCP": "/x/bsl_ls_mcp.py"})
    assert p["kind"] == "stdio"
    assert p["command"] == "uv"
    assert p["file"] == "/x/bsl_ls_mcp.py"


def test_plan_stdio_jar_after_dash_jar():
    spec = {"type": "stdio", "command": "java",
            "args": ["-Dfile.encoding=UTF-8", "-jar", "${BSL_PLATFORM_JAR}", "--platform-path", "${P}"]}
    p = doctor.plan_for_server("bsl-platform", spec, {"BSL_PLATFORM_JAR": "/x/bp.jar"})
    assert p["file"] == "/x/bp.jar"


def test_unsafe_protection_warns_when_conf_unreadable(monkeypatch, tmp_path):
    # UTF-16 без BOM: не «масок нет», а «файл не читается» — это разные диагнозы.
    _platform(monkeypatch, tmp_path, conf_text="")
    (tmp_path / "1cv8" / "conf" / "conf.cfg").write_bytes("SystemLanguage=RU\n".encode("utf-16-le"))
    status, _, detail = doctor.check_unsafe_action_protection()[0]
    assert status == doctor.WARN and "не читается" in detail



def test_prereqs_java_and_claude_not_fatal_when_not_needed(monkeypatch):
    # Профиль analyst: в .mcp.json нет java-сервера, CLI не нужен приложению — не должно быть FAIL.
    monkeypatch.setattr(doctor.shutil, "which", lambda c: None if c in ("java", "claude") else "/x/" + c)
    res = {name: status for status, name, _ in doctor.check_prereqs(needs_java=False)}
    assert res["prereq java"] == doctor.WARN
    assert res["prereq claude"] == doctor.WARN
    res = {name: status for status, name, _ in doctor.check_prereqs(needs_java=True)}
    assert res["prereq java"] == doctor.BAD


@pytest.mark.parametrize("body", ['{"mcpServers": []}', '{"mcpServers": {"x": null}}', '{"mcpServers": null}'])
def test_malformed_mcp_json_reports_fail_not_crash(tmp_path, monkeypatch, capsys, body):
    cfg = tmp_path / ".mcp.json"
    cfg.write_text(body, encoding="utf-8")
    monkeypatch.setattr(doctor.sys, "argv", ["doctor", "--config", str(cfg)])
    with pytest.raises(SystemExit):
        doctor.main()
    out = capsys.readouterr().out
    assert "[FAIL] .mcp.json" in out
    assert "[FAIL] prereq java" not in out


def test_local_only_never_resolves_or_probes_remote_mcp(tmp_path, monkeypatch, capsys):
    import json
    cfg = tmp_path / ".mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"central": {
        "type": "sse", "url": "https://private.example.test/mcp",
        "headers": {"Authorization": "Bearer synthetic-private-token"},
    }}}))
    def forbidden(*args, **kwargs):
        pytest.fail("live probe, resolved config or protection read in local-only mode")
    monkeypatch.setattr(doctor, "_http_ok", forbidden)
    monkeypatch.setattr(doctor, "plan_for_server", forbidden)
    monkeypatch.setattr(doctor, "check_unsafe_action_protection", forbidden)
    monkeypatch.setattr(doctor, "check_prereqs", lambda *args: [])
    monkeypatch.setattr(doctor, "check_com_connector", lambda: [])
    monkeypatch.setattr(doctor, "check_stuck_git_shells", lambda: [])
    monkeypatch.setattr(doctor.sys, "argv", ["doctor", "--config", str(cfg), "--local-only"])
    with pytest.raises(SystemExit) as exc:
        doctor.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "связь не проверена" in out
    assert "private.example" not in out and "synthetic-private-token" not in out


def test_local_only_accepts_existing_absolute_java_outside_path(tmp_path, monkeypatch, capsys):
    import json
    java = tmp_path / ("java.exe" if doctor.os.name == "nt" else "java")
    jar = tmp_path / "compiler.jar"
    java.touch()
    jar.touch()
    cfg = tmp_path / ".mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"bsl-platform": {
        "type": "stdio", "command": str(java), "args": ["-jar", str(jar)],
    }}}))
    monkeypatch.setattr(doctor.shutil, "which", lambda n: None if n == "java" else "/tool/" + n)
    monkeypatch.setattr(doctor, "check_com_connector", lambda: [])
    monkeypatch.setattr(doctor, "check_stuck_git_shells", lambda: [])
    monkeypatch.setattr(doctor.sys, "argv", ["doctor", "--config", str(cfg), "--local-only"])
    with pytest.raises(SystemExit) as exc:
        doctor.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "[FAIL] prereq java" not in out
    assert "[ OK ] mcp bsl-platform" in out
