"""ONEC_1CV8_BIN читается в момент сборки команды, а не при импорте runner."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from onec_metadata.apply import runner  # noqa: E402


def test_env_set_after_import_is_used(monkeypatch):
    monkeypatch.setenv("ONEC_1CV8_BIN", r"C:\p\1606\1cv8.exe")
    cmd = runner.enterprise_cmd(r"srv\ib", "u", "p", r"C:\r.epf", "a;b", r"C:\l.log")
    assert cmd.startswith(r'"C:\p\1606\1cv8.exe" ENTERPRISE')
    assert runner.designer_cmd(r"srv\ib", "u", "p", "/CheckConfig", [], r"C:\l.log").startswith(
        r'"C:\p\1606\1cv8.exe" DESIGNER')


def test_explicit_bin_wins_and_default_without_env(monkeypatch):
    monkeypatch.delenv("ONEC_1CV8_BIN", raising=False)
    assert runner.enterprise_cmd(r"srv\ib", "u", "p", "e", "c", "l", bin="X").startswith('"X"')
    assert runner.enterprise_cmd(r"srv\ib", "u", "p", "e", "c", "l").startswith(f'"{runner.DEFAULT_BIN}"')
