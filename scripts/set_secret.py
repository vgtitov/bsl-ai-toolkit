#!/usr/bin/env python3
"""Внести пароль базы, логин или токен в .env скрытым вводом. Запускает человек в своём терминале.

    python scripts/set_secret.py JIRA_PAT                      # любая переменная (можно несколько)
    python scripts/set_secret.py --ib-pass ERP_TEST            # ONEC_IB_PASS_ERP_TEST
    python scripts/set_secret.py --ib-user --ib-pass ERP_TEST  # ещё и ONEC_IB_USER_ERP_TEST
    python scripts/set_secret.py --ib-user                     # общий логин ONEC_IB_USER

Пишет в .env текущего каталога (другой файл: --env-file). Значение не печатается и в аргументах не
принимается: иначе оно осталось бы в истории команд и в списке процессов.
"""
import argparse
import getpass
import os
import re
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path


def quote(value: str) -> str:
    """Значение для .env в кавычках: без них загрузчики режут всё после « #». Чего загрузчики не прочтут
    обратно, то не пишем."""
    if not value:
        raise ValueError("пустое значение: ничего не записано")
    if not value.isprintable():
        raise ValueError("в значении служебный символ. Если вставляли через Ctrl+V, вставьте правой кнопкой мыши")
    if value != value.strip() or value[0] in "'\"" or value[-1] in "'\"":
        raise ValueError("пробел или кавычка в начале или конце значения: .env такое не сохранит, "
                         "вставьте без них или смените пароль")
    return f'"{value}"' if "'" in value else f"'{value}'"


def set_values(text: str, values: dict) -> str:
    """Текст .env с новыми значениями. Остальные строки не меняются; повтор ключа убирается, потому что
    загрузчики берут разные вхождения."""
    nl = "\r\n" if "\r\n" in text else "\n"
    left, out = dict(values), []
    for line in text.splitlines(keepends=True):
        m = re.match(r"\ufeff?\s*(?:export\s+)?([^\s=#]+)\s*=", line)
        if not m or m.group(1) not in values:
            out.append(line)
        elif m.group(1) in left:
            out.append(m.group(0) + quote(left.pop(m.group(1))) + nl)
    if left and out and not out[-1].endswith(("\n", "\r")):
        out[-1] += nl
    return "".join(out) + "".join(f"{k}={quote(v)}{nl}" for k, v in left.items())


def write_env(path: Path, values: dict) -> None:
    """Записать через временный файл рядом: обрыв не оставит половину .env."""
    path = path.resolve()                                    # .env-ссылка остаётся ссылкой
    try:
        text = path.read_bytes().decode("utf-8") if path.exists() else ""
    except UnicodeDecodeError:
        raise ValueError(f"{path} не в UTF-8: пересохраните файл в UTF-8, ничего не записано") from None
    data = set_values(text, values).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".env.", dir=path.parent)  # права 0600
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def git_would_publish(path: Path) -> bool:
    """Файл лежит в git-репозитории и не закрыт .gitignore (или уже в индексе): секрет уехал бы в коммит."""
    def git(*args):
        return subprocess.run(["git", "-C", str(path.parent), *args], capture_output=True).returncode
    try:
        if git("rev-parse", "--is-inside-work-tree"):
            return False
        return git("check-ignore", "-q", path.name) != 0     # для файла в индексе тоже не 0
    except FileNotFoundError:                                # git не установлен
        return False


def ask(name: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)   # не смог скрыть ввод: отказ, а не ввод на виду
        return getpass.getpass(f"{name} (ввод скрыт, Enter в конце): ")


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Внести пароль, логин или токен в .env скрытым вводом")
    ap.add_argument("names", nargs="*", metavar="ИМЯ", help="имя переменной, например JIRA_PAT (без значения)")
    ap.add_argument("--ib-pass", metavar="КЛЮЧ", help="пароль базы 1С: ONEC_IB_PASS_<КЛЮЧ>, КЛЮЧ — имя базы")
    ap.add_argument("--ib-user", action="store_true",
                    help="логин 1С: с --ib-pass — логин этой базы, без него — общий ONEC_IB_USER")
    ap.add_argument("--env-file", default=".env", help="файл (по умолчанию .env текущего каталога)")
    a = ap.parse_args(argv)

    suffix = f"_{a.ib_pass.upper()}" if a.ib_pass else ""
    names = list(a.names)
    names += [f"ONEC_IB_USER{suffix}"] if a.ib_user else []
    names += [f"ONEC_IB_PASS{suffix}"] if a.ib_pass else []
    if not names:
        ap.error("укажите имя переменной, --ib-pass КЛЮЧ или --ib-user")
    if not all(re.fullmatch(r"[^\W\d][\w.-]*", n) for n in names):   # само имя не печатаем: там могло быть значение
        print("Нужно только имя переменной, без значения и без «=». Значение спрошу отдельно. "
              "Если вы ввели секрет в команде, он остался в истории терминала: смените его.", file=sys.stderr)
        return 2
    path = Path(a.env_file).absolute()
    if not path.parent.is_dir():
        print(f"Нет каталога {path.parent}", file=sys.stderr)
        return 2
    if git_would_publish(path):
        print(f"{path} не закрыт .gitignore, секрет попал бы в git. Добавьте файл в .gitignore и повторите.",
              file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print("Нужен обычный терминал: запустите команду сами в PowerShell или Terminal, не через агента. "
              "В окне Git Bash на Windows: winpty python …", file=sys.stderr)
        return 2
    try:
        values = {}
        for n in dict.fromkeys(names):
            values[n] = ask(n)
            quote(values[n])                                 # ошибку показать сразу, до следующего вопроса
        write_env(path, values)
    except (ValueError, OSError, getpass.GetPassWarning) as e:
        print(f"Не записано: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nОтменено, ничего не записано.", file=sys.stderr)
        return 130
    print(f"Записано в {path}: {', '.join(values)}")
    for n in values:
        if n in os.environ:
            print(f"[!] {n} уже задана в окружении, она главнее .env: уберите её оттуда, иначе останется старое значение")
    return 0


if __name__ == "__main__":
    sys.exit(main())
