"""`--base <имя>` по реестру баз: строка подключения, SSH-хост и ключ учётки из одной записи.

Без реестра запуск по серверной базе требует трёх согласованных ключей: `--base сервер\\база`,
`--host <хост рядом с кластером>` и `--contour <КЛЮЧ>` для пароля. Их собирали руками из таблицы,
и ошибка в одном (хост соседнего кластера, ключ другой базы) обнаруживалась только платформой.
Здесь достаточно имени базы: остальное берётся из записи реестра, явный ключ командной строки
сильнее реестра.

Реестр — TOML с таблицей `[bases]`, ключ записи — имя базы в верхнем регистре
(формат — `config/bases.example.toml`). Где он лежит: `ONEC_BASES_REGISTRY`, иначе единственный
`config/bases.*.toml` (кроме `*.example.toml`) в текущем каталоге или выше.

Registry aliases permit execution only when the record says writable = true.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: реестр не читается, явные ключи работают как раньше
    tomllib = None


def is_registry_name(base: str | None) -> bool:
    """Голое имя базы (не каталог, не «сервер\\база», не путь) — кандидат на поиск в реестре."""
    s = (base or "").strip().strip('"')
    if not s or "\\" in s or "/" in s or s.lower().startswith("file="):
        return False
    if re.match(r"^[a-z]:", s, flags=re.IGNORECASE):
        return False
    return not Path(s).is_dir()


def find_registry(env=None, start: Path | None = None) -> Path | None:
    env = os.environ if env is None else env
    if env.get("ONEC_BASES_REGISTRY"):
        p = Path(env["ONEC_BASES_REGISTRY"]).expanduser()
        if not p.is_file():
            raise SystemExit(f"ONEC_BASES_REGISTRY={p}: файла нет")
        return p
    d = (start or Path.cwd()).resolve()
    for folder in (d, *d.parents):
        found = sorted(p for p in (folder / "config").glob("bases.*.toml")
                       if not p.name.endswith(".example.toml"))
        if len(found) > 1:
            raise SystemExit("несколько реестров баз: " + ", ".join(p.name for p in found)
                             + " — укажи нужный в ONEC_BASES_REGISTRY")
        if found:
            return found[0]
    return None


def lookup(name: str, registry: Path) -> tuple[str, dict]:
    """(КЛЮЧ, запись) по имени базы без учёта регистра: ключ записи или хвост её conn."""
    if tomllib is None:
        raise SystemExit("--base <имя> по реестру нужен Python 3.11+ (tomllib); "
                         "либо укажи --base сервер\\база, --host и --contour явно")
    with registry.open("rb") as f:
        bases = tomllib.load(f).get("bases", {})
    want = name.strip().strip('"').lower()
    # Сначала точный ключ записи; имя из conn — только без него. Одно имя базы живёт на разных
    # серверах (тестовая и боевая копии): первое совпадение по conn увело бы не в ту базу.
    for key, rec in bases.items():
        if key.lower() == want:
            return key.upper(), rec
    by_conn = [(k, r) for k, r in bases.items()
               if str(r.get("conn", "")).rsplit("\\", 1)[-1].lower() == want]
    if len(by_conn) > 1:
        raise SystemExit(f"имя «{name}» неоднозначно: " + ", ".join(
            f"{k} ({r.get('conn')})" for k, r in by_conn) + " — укажи ключ записи или сервер\\база")
    if by_conn:
        return by_conn[0][0].upper(), by_conn[0][1]
    import difflib
    near = [k.upper() for k in difflib.get_close_matches(want, [k.lower() for k in bases], n=3, cutoff=0.75)]
    raise SystemExit(f"базы «{name}» нет в реестре {registry}"
                     + (f"; похожие: {', '.join(near)}" if near else "")
                     + ". Для базы вне реестра укажи --base сервер\\база (или каталог) явно.")


def resolve_base_args(a, writes: bool, env=None, start: Path | None = None) -> None:
    """Если `a.base` — имя из реестра, подставить conn, `--host` и `--contour`. Меняет `a` на месте.

    writes — команда меняет базу (load, deploy-extension, updatedb, repo update/lock/unlock/commit).
    """
    if not is_registry_name(getattr(a, "base", None)):
        return
    registry = find_registry(env, start)
    if registry is None:
        raise SystemExit(f"--base {a.base}: это не каталог и не «сервер\\база», а реестра баз нет "
                         "(ONEC_BASES_REGISTRY или config/bases.<org>.toml)")
    key, rec = lookup(a.base, registry)
    conn = rec.get("conn")
    if not conn:
        raise SystemExit(f"{key}: в реестре нет conn")
    if writes and rec.get("writable") is not True:
        raise SystemExit(f"{key}: execution requires explicit writable=true in the registry")
    name = a.base
    a.base = conn
    if getattr(a, "contour", None) is None and hasattr(a, "contour"):
        a.contour = key
    if hasattr(a, "host") and getattr(a, "host", None) is None:
        ssh = (rec.get("ssh_host") or "").strip()
        if not ssh:
            term = rec.get("terminal") or "?"
            raise SystemExit(f"{key}: SSH к базе не поднят (в реестре пустой ssh_host, терминал {term} — "
                             "только RDP). Запусти с машины рядом с кластером и --host local, "
                             "либо попроси SSH-доступ к контуру")
        a.host = ssh
    print(f"[base] {name} → {conn}"
          + (f" · --host {a.host}" if getattr(a, "host", None) else "")
          + (f" · ключ {a.contour}" if getattr(a, "contour", None) else "")
          + f" · {rec.get('env', '?')} (реестр {registry.name})")
