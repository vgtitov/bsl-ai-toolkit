#!/usr/bin/env python3
"""Проверка текста перед публикацией в публичный issue, PR, комментарий или карточку roadmap.

  python scripts/public_check.py черновик.md [--stoplist ~/приватно/stoplist.txt]
  cat черновик.md | python scripts/public_check.py -
  python scripts/public_check.py --self-test

Находит общие признаки внутренних данных (почта, телефон, IP, внутренние хосты, ключи и токены, личные пути)
и слова из приватного стоп-листа. Стоп-лист (имена организаций, людей, внутренних систем, конкурентов)
лежит ВНЕ репозитория: путь в --stoplist или env PUBLIC_STOPLIST, по слову или /регулярному выражению/ на строку,
`#` комментарий. В репозиторий список не кладём: он сам был бы утечкой.
Это не замена чтению: темы, которые скрипт не увидит (анализ других систем, сравнения, болевые вопросы),
перечислены в чек-листе в конце вывода. Код выхода: 0 чисто, 1 есть находки, 2 ошибка запуска или не задан стоп-лист (без --allow-no-stoplist).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PATTERNS = [
    ("почта", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("телефон", re.compile(r"(?<![\w.])\+?\d[\d\s()-]{8,}\d(?![\w.])")),
    ("ip-адрес", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("внутренний хост", re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.(?:local|lan|corp|internal|intra|intranet|localdomain)\b", re.I)),
    ("служебный поддомен", re.compile(r"\b(?:gitlab|jira|confluence|sd|wiki|sonar|zabbix|nexus|jenkins)\.(?!com\b|org\b|io\b)[\w-]+(?:\.[\w-]+)+", re.I)),
    ("ключ или токен", re.compile(r"\b(?:glpat-|ghp_|gho_|github_pat_|xox[bp]-|sk-[A-Za-z0-9]|AKIA)[\w-]{8,}|\b(?:password|passwd|token|secret|api[_-]?key)\s*[=:]\s*\S{6,}", re.I)),
    ("длинная случайная строка", re.compile(r"\b[A-Fa-f0-9]{40,}\b|\b[A-Za-z0-9+/_-]{40,}={0,2}(?=\s|$|[\"'])")),
    ("личный путь", re.compile(r"/Users/[^/\s]+|/home/[^/\s]+|[A-Za-z]:\\Users\\[^\\\s]+", re.I)),  # public-check: synthetic-fixture
]
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
METADATA_ENUMERATION = re.compile(
    r"<ent:WeekDays>1 2 3 4 5 6 7</ent:WeekDays>|"
    r"<ent:Months>1 2 3 4 5 6 7 8 9 10 11 12</ent:Months>")
SYNTHETIC_FIXTURE_MARKER = "public-check: synthetic-fixture"

CHECKLIST = """Чек-лист перед публикацией (скрипт этого не видит, читайте сами):
 [ ] нет анализа других систем и сравнений с конкурентами или чужими продуктами
 [ ] нет внутренних систем, баз, процессов, названий проектов и команд
 [ ] нет имён организаций и людей (кроме автора обсуждения)
 [ ] нет чувствительных и болевых тем, оценок, приоритетов, сроков и оценок трудозатрат
 [ ] примеры, логи и пути обезличены (вымышленные имена, не выгрузка из рабочей базы)
 [ ] формулировка через пользу людям и статус, а не через чужой опыт или нашу слабость"""


def load_stoplist(path: str | None) -> list[tuple[str, re.Pattern]]:
    path = path or os.environ.get("PUBLIC_STOPLIST") or ""
    if not path:
        return []
    out = []
    for raw in Path(path).expanduser().read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        rx = re.compile(s[1:-1], re.I) if len(s) > 2 and s[0] == s[-1] == "/" else re.compile(r"(?<!\w)" + re.escape(s) + r"(?!\w)", re.I)
        out.append(("стоп-лист", rx))
    return out


def _generic_match(kind: str, match: re.Match, line: str,
                   uuid_spans: list[tuple[int, int]],
                   metadata_spans: list[tuple[int, int]]) -> bool:
    if kind == "ip-адрес" and match.group() == "127.0.0.1":
        return False
    if kind == "длинная случайная строка" and re.fullmatch(
            r"[A-Z][A-Z0-9_]{39,}", match.group()):
        before, after = line[:match.start()], line[match.end():]
        if (before.endswith("$env:") or re.search(r"\bexport\s+$", before)) and re.match(r"\s*=", after):
            return False
    if kind != "телефон":
        return True
    return not (ISO_DATE.fullmatch(match.group())
                or any(start <= match.start() and match.end() <= end
                       for start, end in metadata_spans)
                or any(start <= match.start() < end for start, end in uuid_spans))


def check(text: str, stop: list | None = None, *, include_patterns: bool = True) -> list[tuple[int, str]]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        synthetic_fixture = SYNTHETIC_FIXTURE_MARKER in line
        uuid_spans = [match.span() for match in UUID.finditer(line)]
        metadata_spans = [match.span() for match in METADATA_ENUMERATION.finditer(line)]
        for kind, rx in PATTERNS if include_patterns else []:
            if synthetic_fixture:
                continue
            matches = rx.finditer(line)
            if any(_generic_match(kind, match, line, uuid_spans, metadata_spans) for match in matches):
                found.append((n, kind))  # само значение не печатаем: оно может быть тем, что нельзя светить
        for kind, rx in stop or []:
            if rx.search(line):
                found.append((n, kind))
    return found


def _git_bytes(*args: str) -> bytes:
    result = subprocess.run(
        ["git", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError("git_input")
    return result.stdout


def _patch_text(base_args: list[str]) -> tuple[str, str]:
    patch = _git_bytes(*base_args).decode("utf-8")
    if re.search(r"^(?:GIT binary patch|Binary files .* differ)$", patch, re.MULTILINE):
        raise RuntimeError("binary_diff")
    additions, deletions = [], []
    for line in patch.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            additions.append(line[1:])
        elif line.startswith("-"):
            deletions.append(line[1:])
    return "\n".join(additions), "\n".join(deletions)


def staged_text() -> tuple[str, str, str]:
    """Return staged snapshot, additions, and removals; undecodable input fails closed."""
    paths = _git_bytes(
        "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    pieces = []
    for raw_path in paths.split(b"\0"):
        if not raw_path:
            continue
        path = raw_path.decode("utf-8")
        pieces.extend((path, _git_bytes("show", f":{path}").decode("utf-8")))
    additions, deletions = _patch_text(["diff", "--cached", "--no-ext-diff", "--binary"])
    return "\n".join(pieces), additions, deletions


def git_diff_text(base: str) -> tuple[str, str]:
    """Return a proposed publication range without invoking shell parsing."""
    args = ["diff", "--no-ext-diff", "--binary"]
    if base == "--root":
        args.extend(("--root", "HEAD"))
    else:
        args.append(f"{base}..HEAD")
    return _patch_text(args)


def self_test() -> None:
    bad = {
        "a" + "@b.ru": "почта",
        "+" + "375 29 123-45-67": "телефон",  # public-check: synthetic-fixture
        "ip " + "10.1.2.3": "ip-адрес",  # public-check: synthetic-fixture
        "srv" + ".corp.local": "внутренний хост",  # public-check: synthetic-fixture
        "https://" + "gitlab.example.ru/x": "служебный поддомен",  # public-check: synthetic-fixture
        "token" + " = abcdef123456": "ключ или токен",
        "/Users" + "/ivan/x": "личный путь",
        "ghp_" + "a" * 20: "ключ или токен",
    }
    for t, kind in bad.items():
        assert kind in [k for _, k in check(t)], (t, check(t))
    assert check("Смена точности числа теряет флаг nonNegative в edit-type. Версия v2.7.3, коммит 4f9d115.") == []
    assert check("Релиз 2026-07-31 не является номером телефона.") == []
    fixture = "a@b.ru # public-check: synthetic-fixture"
    assert check(fixture) == []
    assert check(fixture, [("стоп-лист", re.compile("a@b\\.ru"))]) == [(1, "стоп-лист")]
    stop = [("стоп-лист", re.compile(r"(?<!\w)Секретинфо(?!\w)", re.I))]
    assert check("тут секретинфо есть", stop) == [(1, "стоп-лист")]
    assert check("тут секретинфоблок нет", stop) == []
    print("self-test ok")


class _JsonParser(argparse.ArgumentParser):
    """Keep usage diagnostics and argument values out of the report."""

    def error(self, message: str) -> None:
        raise ValueError("usage")


def _json_report(found: list[tuple[int, str]], loaded: bool, error: str | None = None) -> int:
    """Emit one machine report; clean does not replace manual review."""
    print(json.dumps({
        "schema_version": 1,
        "check": "public",
        "status": "error" if error else "findings" if found else "clean",
        "findings": [{"line": n, "kind": kind} for n, kind in found],
        "stoplist_loaded": loaded,
        "error": error,
    }))
    return 2 if error else 1 if found else 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # python scripts/public_check.py --json FILE [--stoplist PATH | --allow-no-stoplist]
    machine = bool(argv and argv[0] == "--json")
    parser = _JsonParser if machine else argparse.ArgumentParser
    ap = parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, add_help=not machine)
    ap.add_argument("file", nargs="?", help="файл или - для stdin")
    ap.add_argument("--stoplist")
    ap.add_argument("--allow-no-stoplist", action="store_true", help="разрешить запуск без стоп-листа (имена организаций и людей не проверяются)")
    source = ap.add_mutually_exclusive_group()
    source.add_argument("--staged", action="store_true", help="проверить staged snapshot и patch")
    source.add_argument("--git-diff", nargs="?", const="--root", metavar="BASE", help="проверить diff BASE..HEAD; без BASE — весь HEAD")
    ap.add_argument("--self-test", action="store_true")
    if machine:
        try:
            a = ap.parse_args(argv[1:])
        except ValueError:
            return _json_report([], False, "usage")
        if a.self_test or (bool(a.file) + bool(a.staged) + (a.git_diff is not None)) != 1:
            return _json_report([], False, "usage")
    else:
        a = ap.parse_args(argv)
    if a.self_test:
        self_test()
        return 0
    if not a.file and not a.staged and a.git_diff is None:
        ap.error("нужен файл или -")
    try:
        removed = ""
        private_snapshot = None
        if a.staged:
            private_snapshot, text, removed = staged_text()
        elif a.git_diff is not None:
            text, removed = git_diff_text(a.git_diff)
        else:
            text = sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8")
        stop = load_stoplist(a.stoplist)
    except (OSError, UnicodeError, re.error, RuntimeError, OverflowError) as e:
        if machine:
            return _json_report([], False, "input")
        if not isinstance(e, OSError):
            raise
        print(f"ошибка: {e}", file=sys.stderr)
        return 2
    if not stop and not a.allow_no_stoplist:
        if machine:
            return _json_report([], False, "stoplist_required")
        print("стоп-лист не задан (--stoplist или PUBLIC_STOPLIST): имена организаций и людей скрипт не ищет, публикацию не разрешаю. "
              "Без списка проверяйте глазами и запускайте с --allow-no-stoplist.", file=sys.stderr)
        return 2
    found = check(text, stop)
    if private_snapshot is not None:
        found += check(private_snapshot, stop, include_patterns=False)
    found += check(removed, stop, include_patterns=False)
    if machine:
        return _json_report(found, bool(stop))
    for n, kind in found:
        print(f"строка {n}: {kind}")
    print(CHECKLIST)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
