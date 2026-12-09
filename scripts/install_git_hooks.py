# /// script
# dependencies = []
# ///
"""Поставить глобальные git-хуки:
  - commit-msg — срезает соавторство/атрибуцию Claude/Anthropic из сообщений коммитов;
  - pre-commit — bsl-guard: блокирует staged *.bsl с обращением к БД в цикле (Запрос…Выполнить()/
    ПолучитьОбъект/.Ссылка. в Пока|Для). В чужих репозиториях (нет detector'а) молча пропускает.
  - pre-push — точка расширения: запускает scripts/hooks/pre-push репозитория (если есть), затем
    штатный git lfs pre-push. Позволяет репозиторию иметь свои pre-push проверки без правок toolkit.
Маленький org-agnostic установщик: всю остальную git-настройку (идентичность по площадкам, токен)
разработчик делает стандартными командами git — см. docs/git.md.

Идемпотентно, кросс-платформенно, только стандартная библиотека:
  - core.hooksPath: берётся существующий; если не задан — ставится ~/.git-global-hooks.
  - копирует scripts/git-hooks/* в этот каталог; чужой commit-msg НЕ затирает (предупреждает).
  - ИСКЛЮЧЕНИЕ: штатный pre-push от `git lfs install` заменяем своим — он есть почти на каждой
    машине и иначе блокировал бы установку, а наш pre-push сам вызывает git lfs pre-push.

Запуск:  uv run scripts/install_git_hooks.py   (или python scripts/install_git_hooks.py)
"""
import hashlib
import os, shutil, stat, subprocess, sys
from pathlib import Path

# Windows-консоль по умолчанию cp1251 — печать '→'/'—'/кириллицы роняет скрипт. Принудительно UTF-8.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

MARKER = "claude-no-coauthor"
SRC = Path(__file__).resolve().parent / "git-hooks"

# SHA-256 of Git LFS v3.7.1 standard pre-push and the three historical
# upgradeable templates declared alongside it, without a final newline:
# https://github.com/git-lfs/git-lfs/blob/v3.7.1/lfs/hook.go
_STOCK_LFS_SHA256 = frozenset({
    "0cec8476701cd9644b35273cacf2739593159d623499cec50e4c80cf0f454351",
    "18e813a35716d552c7e74bfc94ec37072671a9c337317649668b3f0de19457df",
    "911a6ef2ce82426869f449da86b8ca5f7cb6205dfd8236b35ef277b26aef9fed",
    "86afd373bb0831aa263729fb1ce95bcb83ed7fb8f13711af36352d6d8b5379ee",
})


def is_stock_lfs_hook(name, content):
    """Распознать только целиком известный шаблон, не команду внутри обёртки."""
    if name != "pre-push":
        return False
    data = content.encode("utf-8") if isinstance(content, str) else content
    canonical = data.replace(b"\r\n", b"\n").removesuffix(b"\n")
    return hashlib.sha256(canonical).hexdigest() in _STOCK_LFS_SHA256


def gget(key):
    r = subprocess.run(["git", "config", "--global", "--get", key], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def gset(key, value):
    subprocess.run(["git", "config", "--global", key, value], capture_output=True, text=True)


def _target_stat(target):
    try:
        return target.lstat()
    except FileNotFoundError:
        return None


def _special_target(entry):
    return entry is not None and (not stat.S_ISREG(entry.st_mode) or entry.st_nlink > 1)


def main():
    if not SRC.is_dir():
        print(f"[!] нет каталога с хуками: {SRC}", file=sys.stderr)
        return 1
    hooks_dir = gget("core.hooksPath")
    if hooks_dir:
        dst = Path(os.path.expanduser(hooks_dir))
        print(f"[i] core.hooksPath уже задан: {dst}")
    else:
        dst = Path.home() / ".git-global-hooks"
        gset("core.hooksPath", dst.as_posix())
        print(f"[ok] core.hooksPath = {dst.as_posix()}")
    dst.mkdir(parents=True, exist_ok=True)
    skipped = []

    for src_hook in SRC.iterdir():
        if not src_hook.is_file():
            continue
        target = dst / src_hook.name
        existing = _target_stat(target)
        if _special_target(existing):
            skipped.append(src_hook.name)
            print(f"[!] {src_hook.name}: специальный файл или ссылка — не затираю.", file=sys.stderr)
            continue
        if existing is not None:
            cur_bytes = target.read_bytes()
            try:
                cur = cur_bytes.decode("utf-8")
            except UnicodeDecodeError:
                skipped.append(src_hook.name)
                print(f"[!] {src_hook.name}: не UTF-8 — не затираю.", file=sys.stderr)
                continue
            if MARKER in cur:
                # Наш же хук: ОБНОВЛЯЕМ, а не пропускаем. Раньше установка на машине с уже
                # стоящим хуком тихо ничего не делала, и новые версии (например гейт метаданных
                # в pre-push) до разработчика не доезжали — обновление toolkit выглядело успешным,
                # а проверка оставалась старой.
                if cur_bytes.replace(b"\r\n", b"\n") == src_hook.read_bytes().replace(b"\r\n", b"\n"):
                    print(f"[ok] {src_hook.name}: уже актуален")
                    continue
                print(f"[i] {src_hook.name}: обновляю нашу версию хука")
            elif is_stock_lfs_hook(src_hook.name, cur_bytes):
                # Штатный хук от `git lfs install` есть почти на каждой машине. Наш pre-push сам
                # вызывает git lfs pre-push, поэтому замена ничего не ломает, а иначе установка
                # молча не состоялась бы у всех, у кого настроен LFS.
                print(f"[i] {src_hook.name}: заменяю штатный хук Git LFS (наш сам вызывает git lfs pre-push)")
            else:
                skipped.append(src_hook.name)
                print(f"[!] {src_hook.name}: на машине уже есть ДРУГОЙ хук — не затираю. "
                      f"Допиши строку фильтрации из {src_hook} вручную или объедини.", file=sys.stderr)
                continue
        shutil.copyfile(src_hook, target)
        try:
            os.chmod(target, 0o755)
        except OSError:
            pass
        print(f"[ok] поставлен хук {src_hook.name} -> {target}")

    # Гейт метаданных 1С кладём РЯДОМ с хуками: pre-push ищет его в своём каталоге, поэтому защита
    # работает в любом репозитории с исходниками EDT без настройки в самом репозитории.
    gate = Path(__file__).resolve().parent / "check_metadata_regression.py"
    if gate.is_file():
        target = dst / gate.name
        if _special_target(_target_stat(target)):
            skipped.append(gate.name)
            print(f"[!] {gate.name}: специальный файл или ссылка — не затираю.", file=sys.stderr)
        else:
            shutil.copyfile(gate, target)
            print(f"[ok] гейт метаданных -> {target.as_posix()} "
                  f"(выключить в репозитории: git config hooks.metadataGate false)")

    if skipped:
        print("[!] Часть существующих файлов оставлена без изменений: "
              + ", ".join(sorted(skipped)) + ". Проверьте, какие проверки сейчас активны.", file=sys.stderr)
    else:
        print("[готово] коммиты из Claude Code теперь без соавторства/атрибуции Claude. "
              "Идентичность площадок и токен push — см. docs/git.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
