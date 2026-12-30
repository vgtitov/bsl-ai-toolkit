"""set_secret.py: значение попадает в .env и читается загрузчиками, но не попадает в вывод. Данные синтетические."""
import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "mcp")]
s = importlib.import_module("set_secret")
SAMPLE = "synthetic #1 $x 'q' \\"


@pytest.fixture
def term(monkeypatch, tmp_path):
    """Терминал с заранее заданными ответами; каталог — вне git."""
    answers = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(s.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(s.getpass, "getpass", lambda prompt: answers.pop(0))
    return answers


@pytest.mark.parametrize("value", [SAMPLE, "a#b", "x # y", 'двойные " внутри', "a=b=c", "ends\\"])
def test_loaders_read_back_what_was_written(tmp_path, monkeypatch, value):
    env = tmp_path / ".env"
    s.write_env(env, {"SYN_NAME": value})
    monkeypatch.delenv("SYN_NAME", raising=False)
    for module, loader in (("onec_ops_mcp", "load_dotenv_defaults"), ("onec_data_mcp", "load_dotenv_defaults"),
                           ("mr_review", "load_dotenv")):
        getattr(importlib.import_module(module), loader)(tmp_path)
        assert os.environ.pop("SYN_NAME") == value, module


def test_other_lines_stay_and_duplicates_go(tmp_path):
    env = tmp_path / ".env"
    env.write_bytes("\ufeffA=1\r\n# SYN=пример\r\n\r\nexport SYN=old # было\r\nB='2'\r\nSYN=old2\r\nSYN_2=3".encode())
    s.write_env(env, {"SYN": "new", "C": "4"})
    assert env.read_bytes().decode() == \
        "\ufeffA=1\r\n# SYN=пример\r\n\r\nexport SYN='new'\r\nB='2'\r\nSYN_2=3\r\nC='4'\r\n"
    assert [p.name for p in tmp_path.glob(".env*")] == [".env"]


@pytest.mark.parametrize("value", ["", " x", "x ", "'x", 'x"', "a\nb", "\x16"])
def test_unreadable_value_is_refused(term, tmp_path, capsys, value):
    (tmp_path / ".env").write_text("A=1\n", encoding="utf-8")
    term.append(value)
    assert s.main(["SYN"]) == 1
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "A=1\n"


def test_ib_login_and_password_of_one_base(term, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ONEC_IB_PASS_ERP_TEST", "env-value")
    term += ["user-synthetic", SAMPLE]
    assert s.main(["--ib-user", "--ib-pass", "erp_test"]) == 0
    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert re.findall(r"^(\w+)=", text, flags=re.M) == ["ONEC_IB_USER_ERP_TEST", "ONEC_IB_PASS_ERP_TEST"]
    out = "".join(capsys.readouterr())
    assert "уже задана в окружении" in out
    for hidden in (SAMPLE, "user-synthetic", "env-value"):
        assert hidden not in out


def test_value_in_arguments_is_refused_and_not_echoed(term, tmp_path, capsys):
    assert s.main(["SYN=synthetic-value"]) == 2
    assert "synthetic-value" not in "".join(capsys.readouterr()) and not (tmp_path / ".env").exists()


def test_no_terminal_no_input(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "set_secret.py"), "SYN"], cwd=tmp_path,
                       input=b"synthetic-value\n", capture_output=True, timeout=60)
    assert r.returncode == 2 and not (tmp_path / ".env").exists()


def test_not_ignored_env_in_git_is_refused(term, tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    term.append("v")
    assert s.main(["SYN"]) == 2 and not (tmp_path / ".env").exists()
    (tmp_path / ".gitignore").write_text(".env\n", encoding="utf-8")
    assert s.main(["SYN"]) == 0
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", ".env"], check=True)
    assert s.main(["SYN"]) == 2                              # уже в индексе: .gitignore не спасёт


def test_failed_write_keeps_old_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("A=1\n", encoding="utf-8")
    monkeypatch.setattr(s.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("занят")))
    with pytest.raises(OSError):
        s.write_env(env, {"A": "2"})
    assert env.read_text(encoding="utf-8") == "A=1\n" and [p.name for p in tmp_path.glob(".env*")] == [".env"]


def test_scripts_named_in_docs_are_in_git():
    """Скрипт может лежать у автора на диске и не попасть в git из-за .gitignore: так потеряли set_secret.py."""
    r = subprocess.run(["git", "-C", str(ROOT), "ls-files", "scripts"], capture_output=True, text=True)
    if r.returncode or not r.stdout:
        pytest.skip("не git-клон")
    docs = [ROOT / "README.md", ROOT / "docs" / "TOOLS.md", *(ROOT / "core").rglob("*.md")]
    named = {m for d in docs for m in re.findall(r"(?<![\w/.-])scripts/\w+\.(?:py|sh|ps1)\b", d.read_text(encoding="utf-8"))
             if not (d.parent / m).exists()}                 # у навыка бывают свои scripts/ рядом с SKILL.md
    assert named and not named - set(r.stdout.split())
