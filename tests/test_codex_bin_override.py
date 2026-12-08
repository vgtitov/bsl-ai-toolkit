"""find_codex: CODEX_BIN важнее PATH; неверный путь не ломает поиск по PATH."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import second_opinion as so


def test_codex_bin_used_when_file_exists(tmp_path, monkeypatch):
    exe = tmp_path / "codex.cmd"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setenv("CODEX_BIN", str(exe))
    monkeypatch.setattr(so.shutil, "which", lambda _n: None)
    assert so.find_codex() == str(exe)


def test_bad_codex_bin_falls_back_to_path(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_BIN", str(tmp_path / "нет.cmd"))
    monkeypatch.setattr(so.shutil, "which", lambda _n: "/usr/bin/codex")
    assert so.find_codex() == "/usr/bin/codex"


def test_no_codex_anywhere(monkeypatch):
    monkeypatch.delenv("CODEX_BIN", raising=False)
    monkeypatch.setattr(so.shutil, "which", lambda _n: None)
    assert so.find_codex() is None


def test_relative_codex_bin_cannot_select_file_from_current_directory(tmp_path, monkeypatch):
    (tmp_path / "codex.cmd").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_BIN", "codex.cmd")
    monkeypatch.setattr(so.shutil, "which", lambda _n: "/usr/bin/codex")
    assert so.find_codex() == "/usr/bin/codex"
