"""Тесты установщика глобальных git-хуков (scripts/install_git_hooks.py).

Ключевая логика — распознавание ШТАТНОГО pre-push от `git lfs install`: его можно заменить своим
(наш сам вызывает git lfs pre-push), а любой ДРУГОЙ существующий хук затирать нельзя. Механизм
машинно-широкий: ошибка здесь либо молча не поставит защиту, либо снесёт чужой хук.

Запуск:  python -m pytest -q tests/test_install_git_hooks.py
"""
import hashlib
import importlib
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"

STOCK_LFS_HOOK = (
    "#!/bin/sh\n"
    'command -v git-lfs >/dev/null 2>&1 || { printf >&2 "\\n%s\\n\\n" "This repository is '
    "configured for Git LFS but 'git-lfs' was not found on your path.\"; exit 2; }\n"
    'git lfs pre-push "$@"\n'
)


def _mod():
    sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.reload(importlib.import_module("install_git_hooks"))


def test_our_hook_not_treated_as_stock_lfs():
    """Наш хук содержит маркер — трогать его не надо, он уже стоит."""
    m = _mod()
    ours = (SCRIPTS_DIR / "git-hooks" / "pre-push").read_text(encoding="utf-8")
    assert m.MARKER in ours, "в нашем pre-push должен быть маркер, иначе установка не идемпотентна"
    assert m.is_stock_lfs_hook("pre-push", ours) is False


def test_only_exact_known_lfs_fingerprint_is_recognised(monkeypatch):
    """Use a synthetic digest fixture; the real allowlist is from Git LFS source."""
    m = _mod()
    upstream = "0cec8476701cd9644b35273cacf2739593159d623499cec50e4c80cf0f454351"
    assert upstream in m._STOCK_LFS_SHA256
    assert not m.is_stock_lfs_hook("pre-push", STOCK_LFS_HOOK)
    digest = hashlib.sha256(STOCK_LFS_HOOK.removesuffix("\n").encode()).hexdigest()
    monkeypatch.setattr(m, "_STOCK_LFS_SHA256", {digest})
    assert m.is_stock_lfs_hook("pre-push", STOCK_LFS_HOOK)
    assert m.is_stock_lfs_hook("pre-push", STOCK_LFS_HOOK.replace("\n", "\r\n"))
    assert not m.is_stock_lfs_hook("pre-push", STOCK_LFS_HOOK + "./ci/custom.sh\n")
    assert not m.is_stock_lfs_hook("pre-push", STOCK_LFS_HOOK.encode() + b"\xff")


def test_foreign_hook_not_replaced():
    """Чужой pre-push не трогаем — в нём может быть что угодно."""
    foreign = "#!/bin/sh\n# самописный хук команды\n./ci/validate.sh || exit 1\n"
    assert _mod().is_stock_lfs_hook("pre-push", foreign) is False


def test_other_hook_names_never_match():
    """Признак завязан на pre-push: commit-msg/pre-commit заменять по этому правилу нельзя."""
    m = _mod()
    for name in ("commit-msg", "pre-commit", "post-merge"):
        assert m.is_stock_lfs_hook(name, STOCK_LFS_HOOK) is False


def test_our_pre_push_is_safe_without_lfs_repo():
    """Глобальный хук не должен блокировать push там, где LFS не используется.

    Проверяем на тексте: безусловного `exit 2` при отсутствии git-lfs быть не должно, выход
    только после проверки filter=lfs в .gitattributes.
    """
    ours = (SCRIPTS_DIR / "git-hooks" / "pre-push").read_text(encoding="utf-8")
    assert "filter=lfs" in ours, "нужна проверка, что репозиторий реально использует LFS"
    # позиция: сначала проверка filter=lfs, потом единственный exit 2
    assert ours.index("filter=lfs") < ours.index("exit 2")


def test_repo_hook_is_invoked_before_lfs():
    """Проверка репозитория идёт до LFS — иначе бинарники уедут перед отказом push."""
    ours = (SCRIPTS_DIR / "git-hooks" / "pre-push").read_text(encoding="utf-8")
    assert ours.index("scripts/hooks/pre-push") < ours.index("git lfs pre-push")


def _init_repo(path, gitattributes=None):
    path.mkdir(parents=True, exist_ok=True)
    run = lambda *a: subprocess.run(a, cwd=path, capture_output=True, text=True)
    run("git", "init", "-q")
    run("git", "config", "user.email", "t@t")
    run("git", "config", "user.name", "t")
    (path / "f.txt").write_text("x", encoding="utf-8")
    if gitattributes is not None:
        (path / ".gitattributes").write_text(gitattributes, encoding="utf-8")
    run("git", "add", "-A")
    run("git", "commit", "-qm", "init")
    return path


def _repo_uses_lfs(path):
    """Та же проверка, которой пользуется хук: есть ли filter=lfs в .gitattributes."""
    r = subprocess.run(["git", "grep", "-qI", "--no-color", "-e", "filter=lfs",
                        "--", ".gitattributes", "*/.gitattributes"],
                       cwd=path, capture_output=True, text=True)
    return r.returncode == 0


def test_lfs_usage_detection(tmp_path):
    """Ключ к безопасности глобального хука: блокируем push без git-lfs ТОЛЬКО в LFS-репозитории.

    Отсутствие самого git-lfs в процессе теста смоделировать нечем (он ставится в системный PATH),
    поэтому проверяем ровно то условие, по которому хук решает — блокировать или молча пропустить.
    """
    without = _init_repo(tmp_path / "plain")
    with_lfs = _init_repo(tmp_path / "lfs", "*.bin filter=lfs diff=lfs merge=lfs -text\n")
    assert _repo_uses_lfs(without) is False, "в репозитории без LFS хук обязан пропускать push"
    assert _repo_uses_lfs(with_lfs) is True, "в репозитории с LFS хук обязан требовать git-lfs"


def test_no_external_sh_lookup():
    """Хук не должен вызывать внешний `sh`: EDT/EGit даёт урезанный PATH, где его нет.

    Реальный случай: push из EDT падал с "sh: command not found". Репо-хук запускаем напрямую
    (исполняемый) либо в подоболочке — оба варианта не требуют поиска интерпретатора в PATH.
    """
    ours = (SCRIPTS_DIR / "git-hooks" / "pre-push").read_text(encoding="utf-8")
    code = [ln for ln in ours.splitlines() if not ln.lstrip().startswith("#")]
    assert not any(ln.strip().startswith("sh ") or " sh " in ln for ln in code),         "вызов внешнего sh в хуке — он не находится в окружении EDT"
    assert '"$REPO_HOOK" "$@"' in ours, "исполняемый репо-хук должен запускаться напрямую"
    assert '( . "$REPO_HOOK" )' in ours, "нужен фолбэк через подоболочку для неисполняемого файла"


def test_custom_lfs_wrapper_never_replaced(tmp_path, monkeypatch):
    m = _mod()
    source = tmp_path / "source"
    source.mkdir()
    (source / "pre-push").write_bytes((SCRIPTS_DIR / "git-hooks" / "pre-push").read_bytes())
    dest = tmp_path / "hooks"
    dest.mkdir()
    hook = dest / "pre-push"
    foreign = (b'#!/bin/sh\r\n./ci/keep-sensitive-check.sh || exit 1\r\n'
               b'git lfs pre-push "$@"\r\n# non-UTF8 \xff\r\n')
    hook.write_bytes(foreign)
    monkeypatch.setattr(m, "SRC", source)
    monkeypatch.setattr(m, "gget", lambda _: str(dest))
    assert m.main() == 0
    assert hook.read_bytes() == foreign


def test_pre_push_link_is_not_treated_as_managed(tmp_path, monkeypatch):
    import pytest
    m = _mod()
    source = tmp_path / "source"
    source.mkdir()
    (source / "pre-push").write_bytes((SCRIPTS_DIR / "git-hooks" / "pre-push").read_bytes())
    dest = tmp_path / "hooks"
    dest.mkdir()
    foreign = tmp_path / "other-hook"
    foreign.write_bytes(STOCK_LFS_HOOK.encode())
    hook = dest / "pre-push"
    try:
        hook.symlink_to(foreign)
    except OSError:
        pytest.skip("symlinks unavailable")
    monkeypatch.setattr(m, "SRC", source)
    monkeypatch.setattr(m, "gget", lambda _: str(dest))
    digest = hashlib.sha256(STOCK_LFS_HOOK.removesuffix("\n").encode()).hexdigest()
    monkeypatch.setattr(m, "_STOCK_LFS_SHA256", {digest})
    assert m.main() == 0
    assert hook.is_symlink() and foreign.read_bytes() == STOCK_LFS_HOOK.encode()


def _check_gate_link(tmp_path, monkeypatch, capsys, setup_link):
    import pytest
    m = _mod()
    source = tmp_path / "source"
    source.mkdir()
    dest = tmp_path / "hooks"
    dest.mkdir()
    foreign = tmp_path / "other-gate"
    foreign.write_bytes(b"keep this external target")
    gate = dest / "check_metadata_regression.py"
    try:
        setup_link(gate, foreign)
    except OSError:
        pytest.skip("links unavailable")
    monkeypatch.setattr(m, "SRC", source)
    monkeypatch.setattr(m, "gget", lambda _: str(dest))
    old = gate.lstat()
    assert m.main() == 0
    assert foreign.read_bytes() == b"keep this external target"
    assert gate.lstat().st_ino == old.st_ino
    result = capsys.readouterr()
    assert "оставлена без изменений" in result.err and "[готово]" not in result.out


def test_gate_symlink_is_not_written(tmp_path, monkeypatch, capsys):
    _check_gate_link(tmp_path, monkeypatch, capsys, lambda gate, foreign: gate.symlink_to(foreign))


def test_gate_hardlink_is_not_written(tmp_path, monkeypatch, capsys):
    import os
    _check_gate_link(tmp_path, monkeypatch, capsys, lambda gate, foreign: os.link(foreign, gate))
