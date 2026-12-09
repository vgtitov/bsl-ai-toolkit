# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp<2"]  # mcp 2.0.0 убрал mcp.server.fastmcp
# ///
"""MCP-сервер onec-data — слой ДАННЫХ живой ИБ 1С (read-only). Архитектура и лестница
уровней: docs/data-access-architecture.md; план: docs/data-access-implementation-plan.md.

Два бэкенда за одним MCP:
  L1–L2  стандартный OData (odata/standard.odata) — метаданные, чтение, виртуальные
         таблицы функциями Balance/Turnovers/SliceLast/SliceFirst; ноль доработок ИБ;
  L3     отладочный HTTP-сервис расширения ai_debug (extensions/ai_debug) — произвольный
         запрос/СКД-отчёт/настройки/вызов whitelist-метода ОТ ИМЕНИ пользователя.

Режимы выполнения (аргумент mode у L3-инструментов):
  "user"        — сеанс аутентифицированного пользователя, RLS честный (по умолчанию);
  "privileged"  — сервер выполняет в привилегированном режиме (RLS обходится) ТОЛЬКО если
                  это разрешено настройками расширения на конкретной базе (тест-контур).
Двойной гейт: env ONEC_DATA_FORBID_PRIVILEGED=1 запрещает privileged ещё на клиенте
(для прод-профилей), серверный гейт — aidbg_Настройки в расширении.

Безопасность: write-инструментов НЕТ by design; ПДн-маскирование включено по умолчанию
(ONEC_DATA_MASK_FIELDS, выключение ONEC_DATA_MASK_OFF=1 — только для тест-баз); лимит
строк ответа (ONEC_DATA_MAX_ROWS); пароли — только из env/файла учёток, в аргументах и
выводе инструментов их нет; вызовы L3 журналируются сервером расширения.

ENV: ONEC_DATA_BASE_URL (обязателен, напр. http://srv/erp_test) · ONEC_DATA_ODATA_PATH
(=/odata/standard.odata) · ONEC_DATA_DEBUG_PATH (=/hs/aidbg) · учётки: ONEC_DATA_LOGIN/
ONEC_DATA_PASSWORD (пользователь по умолчанию) и/или ONEC_DATA_USERS=путь к json
{alias: {"login":…,"password":…}} + ONEC_DATA_DEFAULT_USER=alias · ONEC_DATA_MAX_ROWS
(=200) · ONEC_DATA_TIMEOUT (=120) · ONEC_DATA_MASK_FIELDS / ONEC_DATA_MASK_OFF ·
ONEC_DATA_FORBID_PRIVILEGED · ONEC_DATA_PRESETS=путь к json преднастроек.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


def load_dotenv_defaults(*dirs):
    """Подхватить KEY=VALUE из .env; установленные env не перетираются. По умолчанию —
    ТОЛЬКО каталог скрипта и корень репо (НЕ произвольный CWD: MCP, запущенный из чужого
    каталога, не должен подхватить подложенные креды/BASE_URL)."""
    here = os.path.dirname(os.path.abspath(__file__))
    search = list(dirs) or [here, os.path.dirname(here)]
    added = {}
    for d in search:
        path = os.path.join(d, ".env")
        if not os.path.isfile(path):
            continue
        try:
            lines = open(path, "r", encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if v[:1] not in ("'", '"'):        # срезать inline-комментарий у некавыченного значения
                if v.startswith("#"):
                    v = ""
                else:
                    cut = min([i for i in (v.find(" #"), v.find("\t#")) if i != -1], default=-1)
                    if cut != -1:
                        v = v[:cut].strip()
            v = v.strip("'\"")
            if k and v and k not in os.environ:  # пустое значение = «взять дефолт», не выставляем
                os.environ[k] = v
                added[k] = v
    return added


# ── конфигурация ──────────────────────────────────────────────────────────────

# Поля с ПДн, маскируемые по умолчанию (подстрока в имени поля, регистронезависимо).
# Токены имён полей и дополнительные шаблоны значений: config/depersonalize.default.json (прежние шаблоны ИНН, СНИЛС, email, карт, паспортов и ФИО остаются в _VALUE_PII ниже).
# Fail-closed: нет файла или он битый, значит MCP не стартует (запасного короткого списка нет, он молча пропускал бы секреты).
def _load_defaults():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "depersonalize.default.json")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        fields = cfg["mask_fields"]
        if not (isinstance(fields, list) and fields and all(isinstance(t, str) and t.strip() for t in fields)):
            raise ValueError("mask_fields должен быть непустым списком строк")
        return fields, [re.compile(p["regex"]) for p in cfg["value_patterns"]]
    except (OSError, ValueError, KeyError, TypeError, re.error) as e:
        raise RuntimeError("onec-data: маска по умолчанию не загружена из %s (%s); без неё сервер не запускается" % (path, e))


DEFAULT_MASK_TOKENS, _EXTRA_VALUE_PII = _load_defaults()
MASK_VALUE = "***"


def _int_env(name, default):
    """int из env с фолбэком на дефолт (мусор в переменной не должен ронять каждый вызов)."""
    try:
        return int(os.environ.get(name, "") or default)
    except (ValueError, TypeError):
        return default


def _cfg():
    base = os.environ.get("ONEC_DATA_BASE_URL", "").rstrip("/")
    return {
        "base_url": base,
        "odata_path": os.environ.get("ONEC_DATA_ODATA_PATH", "/odata/standard.odata"),
        "debug_path": os.environ.get("ONEC_DATA_DEBUG_PATH", "/hs/aidbg"),
        "max_rows": _int_env("ONEC_DATA_MAX_ROWS", 200),
        "timeout": _int_env("ONEC_DATA_TIMEOUT", 120),
    }


def _users():
    """Реестр учёток: {alias: (login, password)}. Источники: файл ONEC_DATA_USERS (json)
    и/или пара ONEC_DATA_LOGIN/PASSWORD (alias 'default'). Пароли наружу не отдаются."""
    reg = {}
    path = os.environ.get("ONEC_DATA_USERS", "")
    if path and os.path.isfile(path):
        try:
            data = json.loads(open(path, "r", encoding="utf-8").read())
            for alias, cred in data.items():
                if isinstance(cred, dict) and "login" in cred:
                    reg[alias] = (str(cred["login"]), str(cred.get("password", "")))
        except (OSError, ValueError) as e:
            reg["__error__"] = ("", "файл учёток не разобран: %s" % e)
    login = os.environ.get("ONEC_DATA_LOGIN", "")
    if login and "default" not in reg:
        reg["default"] = (login, os.environ.get("ONEC_DATA_PASSWORD", ""))
    return reg


def _resolve_user(user=""):
    """alias → (login, password, alias). Пустой alias → ONEC_DATA_DEFAULT_USER → 'default'.
    Ошибка разбора файла учёток НЕ блокирует рабочие alias'ы (напр. default из env-логина);
    она всплывает только если запрошенный alias действительно не найден."""
    reg = _users()
    file_error = reg.pop("__error__", None)
    alias = user or os.environ.get("ONEC_DATA_DEFAULT_USER", "") or "default"
    if alias not in reg:
        if file_error:
            raise RuntimeError("учётка '%s' недоступна: %s" % (alias, file_error[1]))
        known = ", ".join(sorted(reg)) or "(пусто)"
        raise RuntimeError("учётка '%s' не найдена; известные: %s "
                           "(ONEC_DATA_USERS / ONEC_DATA_LOGIN)" % (alias, known))
    login, password = reg[alias]
    return login, password, alias


# ── HTTP ──────────────────────────────────────────────────────────────────────

def _origin(url):
    parts = urllib.parse.urlsplit(url)
    port = parts.port
    if port is None:
        port = {"http": 80, "https": 443}.get(parts.scheme)
    return parts.scheme, parts.hostname, port


class _OriginBoundAuthRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            try:
                same_origin = _origin(req.full_url) == _origin(redirected.full_url)
            except ValueError as exc:
                raise urllib.error.URLError("некорректный адрес перенаправления") from exc
            if not same_origin:
                redirected.remove_header("Authorization")
        return redirected


def _http(method, url, login, password, body=None, timeout=None):
    """Один HTTP-вызов с Basic-auth. Возвращает (status, data) — data распарсен из JSON,
    иначе сырой текст. Ошибки сети/HTTP не бросаются, а возвращаются кодом+телом."""
    timeout = timeout or _cfg()["timeout"]
    headers = {
        "Authorization": "Basic " + base64.b64encode(
            ("%s:%s" % (login, password)).encode("utf-8")).decode("ascii"),
        "Accept": "application/json",
    }
    payload = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        opener = urllib.request.build_opener(_OriginBoundAuthRedirect())
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        status = e.code
    except (urllib.error.URLError, OSError) as e:
        return 0, {"error": "сеть/URL: %s" % getattr(e, "reason", e)}
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def _err(status, data, where):
    msg = data.get("error") if isinstance(data, dict) else str(data)
    return {"error": "%s: HTTP %s — %s" % (where, status, str(_mask_err(msg))[:500])}


# ── маскирование и лимиты ─────────────────────────────────────────────────────

# Маскирование ПДн по ЗНАЧЕНИЮ (regex) — защита от обхода маски по имени поля алиасом
# в запросе (`ВЫБРАТЬ ИНН КАК X`). Ловит распространённые форматы независимо от имени поля.
_VALUE_PII = [
    re.compile(r"\b\d{10}\b|\b\d{12}\b"),                       # ИНН юр./физ.
    re.compile(r"\b\d{3}-\d{3}-\d{3}[ -]?\d{2}\b"),             # СНИЛС
    re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}\.[\w.-]{1,255}"),       # email (границы: без квадратичного отката)
    re.compile(r"(?<!\d)(?:\+7|8)[\s(-]?\d{3}[\s)-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)"),  # телефон РФ
    re.compile(r"\b(?:\d[ -]?){16}\b"),                          # карта 16 цифр
    re.compile(r"(?<!\d)\d{4}[ ]\d{6}(?!\d)|(?<!\d)\d{2}[ ]\d{2}[ ]\d{6}(?!\d)"),  # паспорт РФ «4512 345678»
    re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{7}(?!\d)"),          # паспорт РБ «MP1234567»
    # ФИО в любом регистре частей: «Фамилия Имя Отчество» (отчество по окончанию), «Фамилия И.О.», «И.О. Фамилия»
    re.compile(r"(?<![А-Яа-яЁё])[А-ЯЁ][а-яёА-ЯЁ]+(?:-[А-ЯЁ][а-яёА-ЯЁ]+)?\s+[А-ЯЁ][а-яёА-ЯЁ]+(?:-[А-ЯЁ][а-яёА-ЯЁ]+)?\s+"
               r"[А-ЯЁ][а-яёА-ЯЁ]*(?i:ич|вна|чна|ична|оглы|кызы)(?![А-Яа-яЁё])"),
    re.compile(r"(?<![А-Яа-яЁё-])[А-ЯЁ][а-яёА-ЯЁ]+(?:-[А-ЯЁ][а-яёА-ЯЁ]+)?\s+[А-ЯЁ]\.\s?[А-ЯЁ]\."),
    re.compile(r"(?<![А-Яа-яЁё])[А-ЯЁ]\.\s?[А-ЯЁ]\.\s?[А-ЯЁ][а-яёА-ЯЁ]+(?:-[А-ЯЁ][а-яёА-ЯЁ]+)?"),
]

# Технические имена, содержащие «имя», но не персональные: ИмяФайла, ИмяПоля и т. п.
_TECH_NAME = re.compile(r"имя(?:файла|поля|параметра|объекта|реквизита|таблицы|колонки|свойства|метода|"
                        r"процедуры|события|макета|формы|команды)")
# Ссылка на человека по имени поля; рядом с серией паспорта маскируется номер документа.
_PERSON_KEY = re.compile(r"сотрудник|физлиц|физическ|работник")
_DOC_SIBLING_KEY = re.compile(r"паспорт")
_DOC_NUMBER_KEY = re.compile(r"^(?:номер|номердокумента|кемвыдан|выдан|датавыдачи)$")
_GUID_RX = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _mask_tokens():
    if os.environ.get("ONEC_DATA_MASK_OFF", "") == "1":
        return []
    extra = os.environ.get("ONEC_DATA_MASK_FIELDS", "")   # добавляет к списку по умолчанию, не заменяет его
    return [t.strip().lower() for t in list(DEFAULT_MASK_TOKENS) + extra.split(",") if t.strip()]


def _mask_scalar(value):
    """Маскирование по значению для строк (ПДн-паттерны). Не-строки — как есть."""
    if not isinstance(value, str):
        return value
    for rx in _VALUE_PII + _EXTRA_VALUE_PII:
        value = rx.sub(MASK_VALUE, value)
    return value


def _mask_err(msg):
    """Сообщения об ошибках тоже могут нести ПДн (текст запроса, имя в ответе сервера)."""
    if not _mask_tokens():
        return msg
    if not isinstance(msg, str):
        msg = json.dumps(mask_deep(msg), ensure_ascii=False)
    if len(msg) > 2000:                  # длинное сообщение не режем (граница могла бы рассечь ФИО), прячем целиком
        return "(текст ошибки длиннее 2000 знаков скрыт)"
    return _mask_scalar(msg)


def _pii_key(key, tokens):
    k = str(key).lower()
    k_plain = _TECH_NAME.sub("", k)          # исключение только для стандартного токена «имя»
    return any((t in k_plain) if t == "имя" else (t in k) for t in tokens)


def _person_type(d):
    """Тип ссылки указывает на человека: Справочник.Сотрудники, Справочник.ФизическиеЛица."""
    return any(isinstance(d.get(k), str) and _PERSON_KEY.search(d[k].lower()) for k in ("_ref", "_type", "type"))


def _mask_person_ref(d, tokens):
    """Ссылка на человека: uuid и представление скрываются, тип ссылки остаётся (если в нём нет GUID),
    прочие поля проходят обычную маску."""
    out = {}
    doc = any(_DOC_SIBLING_KEY.search(str(k).lower()) for k in d)
    for k, v in d.items():
        if k in ("uuid", "presentation"):
            out[k] = MASK_VALUE
        elif k in ("_ref", "_type", "type"):
            out[k] = MASK_VALUE if (_pii_key(k, tokens) or (isinstance(v, str) and _GUID_RX.search(v))) else _mask_scalar(v)
        elif doc and _DOC_NUMBER_KEY.match(str(k).lower()):
            out[k] = MASK_VALUE
        else:
            out[k] = _mask_value(k, v, tokens)
    return out


def _mask_value(key, value, tokens):
    # 1) имя поля совпало с ПДн-токеном → маскируем ЦЕЛИКОМ (любой тип, включая dict/list:
    #    ссылка {_ref,uuid,presentation}, структура ДанныеПаспорта={Серия,Номер} и т.п.)
    if _pii_key(key, tokens):
        return MASK_VALUE
    # 2) ссылка на человека (по имени поля, по типу ссылки или по форме представления)
    if isinstance(value, dict) and ("uuid" in value or "presentation" in value) and (
            _PERSON_KEY.search(str(key).lower()) or _person_type(value)
            or _mask_scalar(value.get("presentation")) != value.get("presentation")):
        return _mask_person_ref(value, tokens)
    # 3) иначе — рекурсия по составным и маскирование по значению для скаляров
    if isinstance(value, dict):
        doc = any(_DOC_SIBLING_KEY.search(str(k).lower()) for k in value)
        return {k: (MASK_VALUE if doc and _DOC_NUMBER_KEY.match(str(k).lower()) else _mask_value(k, v, tokens))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_value(key, v, tokens) for v in value]
    return _mask_scalar(value)


def mask_deep(obj):
    """Прогнать любой JSON-совместимый объект через маскирование (по имени ключа +
    по значению). Для результатов, где нет «строк-словарей»: settings, call, raw."""
    tokens = _mask_tokens()
    if not tokens:
        return obj
    return _mask_value("", obj, tokens)


def mask_rows(rows):
    tokens = _mask_tokens()
    if not tokens:
        return rows
    return [_mask_value("", r, tokens) for r in rows]


def _clamp_rows(rows, top=0):
    """Обрезать до лимита; вернуть (строки, показано, всего_получено)."""
    limit = _cfg()["max_rows"]
    if top and top > 0:
        limit = min(top, limit)
    total = len(rows)
    return rows[:limit], min(total, limit), total


# ── L1–L2: OData ──────────────────────────────────────────────────────────────

def _odata_url(tail, query_pairs=None):
    c = _cfg()
    if not c["base_url"]:
        raise RuntimeError("не задан ONEC_DATA_BASE_URL (адрес публикации ИБ)")
    # кириллица в именах сущностей и значениях ОБЯЗАНА кодироваться (http.client шлёт ascii);
    # скобки/кавычки/запятые оставляем — синтаксис OData-функций и литералов
    url = c["base_url"] + c["odata_path"] + "/" + urllib.parse.quote(tail, safe="'(),=_-.")
    pairs = [("$format", "json")] + (query_pairs or [])
    return url + "?" + "&".join("%s=%s" % (k, urllib.parse.quote(str(v), safe="'(),=_-.$"))
                                for k, v in pairs if v not in ("", None, 0))


def _eff_top(top):
    """Эффективный серверный $top: отрицательное → 0 (значит max_rows); больше max — max."""
    top = max(0, int(top or 0))
    return min(top, _cfg()["max_rows"]) if top else _cfg()["max_rows"]


def _strict_odata_table(data):
    return (isinstance(data, dict) and not {"error", "odata.error"}.intersection(data)
            and isinstance(data.get("value"), list)
            and all(isinstance(row, dict) for row in data["value"]))


def odata_read(entity, filter="", select="", top=0, skip=0, order="", expand="", user="", *, strict_table=False):
    """Чтение сущности OData (Catalog_…, Document_…, InformationRegister_… и т.д.)."""
    login, password, alias = _resolve_user(user)
    top = max(0, int(top or 0))
    pairs = [("$filter", filter), ("$select", select), ("$orderby", order),
             ("$expand", expand), ("$top", _eff_top(top)),
             ("$skip", max(0, int(skip or 0)))]
    url = _odata_url(entity, pairs)
    status, data = _http("GET", url, login, password)
    if status != 200:
        return _err(status, data, "OData %s" % entity)
    if strict_table and not _strict_odata_table(data):
        return {"error": "OData не вернуло ожидаемую таблицу."}
    rows = data.get("value", []) if isinstance(data, dict) else []
    rows, shown, total = _clamp_rows(rows, top)
    return {"user": alias, "entity": entity, "rows": mask_rows(rows),
            "shown": shown, "fetched": total,
            "note": "получено в ответе %d, показано %d (лимит ONEC_DATA_MAX_ROWS; "
                    "полное число строк в базе неизвестно при $top)" % (total, shown)}


_ISO_DT = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _odata_literal(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if _ISO_DT.match(s):
        return "datetime'%s'" % (s if "T" in s else s + "T00:00:00")
    if _UUID.match(s):
        return "guid'%s'" % s
    return "'%s'" % s.replace("'", "''")


def odata_virtual(register, func, params=None, select="", top=0, user="", *, strict_table=False):
    """Виртуальная таблица регистра функцией OData: Balance | Turnovers |
    BalanceAndTurnovers | SliceLast | SliceFirst. register — имя сущности OData
    (напр. AccumulationRegister_ТоварыНаСкладах), params — {Period: ISO-дата,
    Condition: строка условия, …}."""
    login, password, alias = _resolve_user(user)
    top = max(0, int(top or 0))
    args = ",".join("%s=%s" % (k, _odata_literal(v)) for k, v in (params or {}).items())
    tail = "%s_%s(%s)" % (register, func, args)
    pairs = [("$select", select), ("$top", _eff_top(top))]
    url = _odata_url(tail, pairs)
    status, data = _http("GET", url, login, password)
    if status != 200:
        return _err(status, data, "OData %s_%s" % (register, func))
    if strict_table and not _strict_odata_table(data):
        return {"error": "OData не вернуло ожидаемую таблицу."}
    rows = data.get("value", []) if isinstance(data, dict) else []
    rows, shown, total = _clamp_rows(rows, top)
    return {"user": alias, "function": "%s_%s" % (register, func), "rows": mask_rows(rows),
            "shown": shown, "fetched": total}


def odata_metadata(mask="", entity="", user="", limit=200):
    """$metadata: без entity — список сущностей (фильтр по подстроке mask);
    с entity — свойства конкретной сущности (имя, тип, nullable)."""
    login, password, alias = _resolve_user(user)
    c = _cfg()
    if not c["base_url"]:
        raise RuntimeError("не задан ONEC_DATA_BASE_URL")
    url = c["base_url"] + c["odata_path"] + "/$metadata"
    status, data = _http("GET", url, login, password)
    if status != 200:
        return _err(status, data, "OData $metadata")
    text = data if isinstance(data, str) else json.dumps(data)
    # защита от XXE/billion-laughs: в легитимном $metadata 1С DTD/ENTITY не бывает
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        return {"error": "$metadata содержит DTD/ENTITY — парсинг отклонён (безопасность)"}
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        return {"error": "не разобран $metadata: %s" % e}
    types = [el for el in root.iter() if el.tag.endswith("}EntityType") or el.tag == "EntityType"]
    if entity:
        for el in types:
            if el.get("Name") == entity:
                props = [{"name": p.get("Name"), "type": p.get("Type"),
                          "nullable": p.get("Nullable", "true")}
                         for p in el if p.tag.endswith("Property") and not p.tag.endswith("NavigationProperty")]
                return {"user": alias, "entity": entity, "properties": props}
        return {"error": "сущность '%s' не найдена в $metadata" % entity}
    names = [n for el in types if (n := el.get("Name"))]
    if mask:
        ml = mask.lower()
        names = [n for n in names if ml in n.lower()]
    return {"user": alias, "entities": names[:limit], "shown": min(len(names), limit),
            "total": len(names)}


# ── L3: отладочный сервис ai_debug ────────────────────────────────────────────

def _debug_post(op, payload, user="", mode="user") -> dict:
    if mode not in ("user", "privileged"):
        return {"error": "mode должен быть 'user' или 'privileged'"}
    # fail-closed: ЛЮБОЕ непустое значение флага запрещает privileged (не только "1")
    if mode == "privileged" and os.environ.get("ONEC_DATA_FORBID_PRIVILEGED", "").strip():
        return {"error": "привилегированный режим запрещён на этом клиенте "
                         "(ONEC_DATA_FORBID_PRIVILEGED задан) — профиль прод-контура"}
    login, password, alias = _resolve_user(user)
    c = _cfg()
    if not c["base_url"]:
        raise RuntimeError("не задан ONEC_DATA_BASE_URL")
    url = c["base_url"] + c["debug_path"] + "/" + op
    body = dict(payload)
    body["mode"] = mode
    status, data = _http("POST", url, login, password, body=body)
    if status != 200:
        return _err(status, data, "ai_debug/%s" % op)
    context = {"user": alias, "mode": mode}
    if not isinstance(data, dict) or (
        op in ("query", "report") and not isinstance(data.get("rows", []), list)
    ):
        return {**context, "error": "ai_debug/%s: неожиданный формат ответа" % op}
    if "error" in data:
        return {**context, "error": "ai_debug/%s: сервер вернул ошибку" % op}
    return {**mask_deep(data), **context}


def debug_query(text, params=None, user="", mode="user", top=0) -> dict:
    """Произвольный текст запроса 1С через ai_debug; RLS — по режиму."""
    return _debug_post("query", {"text": text, "params": params or {}, "top": _eff_top(top)},
                       user, mode)


def debug_report(report, variant="", params=None, filters=None, user="", mode="user", top=0) -> dict:
    """СКД-отчёт конфигурации/расширения: вариант настроек + параметры + отборы →
    таблица значений. filters: [{field, kind, value}], kind — вид сравнения
    (Равно, ВСписке, Содержит …)."""
    return _debug_post("report", {"report": report, "variant": variant,
                                  "params": params or {}, "filters": filters or [],
                                  "top": _eff_top(top)},
                       user, mode)


def debug_settings(what, names=None, params=None, target_user="", user="", mode="user"):
    """Настройки ИБ: what = constants | functional_options | user_settings | access.
    names — имена констант/ФО/ключи настроек; params — параметры ФО;
    target_user — чей контекст смотрим (для user_settings/access)."""
    return _debug_post("settings", {"what": what, "names": names or [],
                                    "params": params or {}, "target_user": target_user},
                       user, mode)


def debug_call(method, args=None, user="", mode="user"):
    """Вызов экспортного метода 'ОбщийМодуль.Функция' из whitelist расширения
    (aidbg_Настройки.РазрешенныеМетоды). Не входящие в whitelist сервер отклоняет."""
    return _debug_post("call", {"method": method, "args": args or []}, user, mode)


def debug_health(user="") -> dict:
    """Самопроверка канала L3: версия расширения, под кем сеанс, что разрешено."""
    login, password, alias = _resolve_user(user)
    c = _cfg()
    if not c["base_url"]:
        raise RuntimeError("не задан ONEC_DATA_BASE_URL")
    status, data = _http("GET", c["base_url"] + c["debug_path"] + "/health", login, password)
    if status != 200:
        return _err(status, data, "ai_debug/health")
    if not isinstance(data, dict):
        return {"user": alias, "error": "ai_debug/health: ожидался JSON-объект"}
    fields = ("version", "session_user", "privileged_allowed", "methods_whitelist", "max_rows")
    return {"user": alias, **mask_deep({key: data[key] for key in fields if key in data})}


# ── RLS-матрица ───────────────────────────────────────────────────────────────

def rls_probe(users, query_text="", params=None, entity="", filter="", top=50, sample=5):
    """Одна и та же выборка под несколькими пользователями (строго mode=user) →
    матрица «кто сколько/что видит». query_text → через ai_debug, иначе entity → OData."""
    if not users:
        return {"error": "укажи users — список alias учёток (ONEC_DATA_USERS)"}
    if not query_text and not entity:
        return {"error": "нужен query_text (ai_debug) или entity (OData)"}
    top = max(0, top)
    matrix, counts = {}, {}
    truncated = False  # хоть у кого-то счётчик упёрся в лимит → равенство недостоверно
    for alias in users:
        try:
            if query_text:
                res = debug_query(query_text, params=params, user=alias, mode="user", top=top)
            else:
                # у OData fetched = число строк ПОСЛЕ серверного $top, а не всего в базе
                res = odata_read(entity, filter=filter, top=top, user=alias)
        except RuntimeError as e:  # напр. alias не найден — не рушим всю матрицу
            res = {"error": str(e)}
        if "error" in res:
            matrix[alias] = {"error": res["error"]}
            counts[alias] = None
        else:
            rows = res.get("rows", [])
            cnt = int(res.get("fetched", len(rows)) or 0)
            limit = min(top, _cfg()["max_rows"]) if top else _cfg()["max_rows"]
            hit_limit = (not query_text) and cnt >= limit  # усечение возможно только по OData-пути
            if hit_limit:
                truncated = True
            matrix[alias] = {"count": cnt, "truncated": hit_limit, "sample": rows[:sample]}
            counts[alias] = cnt
    seen = [c for c in counts.values() if c is not None]
    if not seen:
        verdict = "вердикт невозможен — все запросы завершились ошибкой (см. matrix)"
    elif len(set(seen)) > 1:
        verdict = "число строк РАЗЛИЧАЕТСЯ по пользователям — RLS (или права) влияет на выборку"
    elif truncated:
        verdict = ("счётчики равны, но упёрлись в лимит строк (OData $top) — равенство "
                   "недостоверно; повтори с бо́льшим top или через query_text (честный fetched)")
    else:
        verdict = "у всех пользователей одинаковое число строк — эффекта RLS в этой выборке не видно"
    return {"matrix": matrix, "counts": counts, "verdict": verdict}


# ── преднастройки (пресеты) ───────────────────────────────────────────────────

def load_presets():
    """Файл ONEC_DATA_PRESETS (json): {имя: {kind: query|report|read|virtual|call,
    args: {…}, params_allowed: […], mode: user|privileged, user: alias, description, output_fields: […]}}."""
    path = os.environ.get("ONEC_DATA_PRESETS", "")
    if not path:
        return {}
    if not os.path.isfile(path):
        raise RuntimeError("файл пресетов не найден: %s" % path)
    return json.loads(open(path, "r", encoding="utf-8").read())


_PRESET_KINDS = {"query", "report", "read", "virtual", "call"}
_PRESET_OUTPUT_KEY = re.compile(r"[^\W\d]\w{0,127}\Z")
_PRESET_OUTPUT_ERROR = "Пресет не вернул таблицу в безопасном формате."


def _project_preset_rows(result, fields, tokens):
    """Emit only approved aliases with scalar values; never re-emit backend metadata/errors."""
    if not isinstance(result, dict) or "error" in result or not isinstance(result.get("rows"), list):
        return {"error": _PRESET_OUTPUT_ERROR}
    rows = result["rows"]
    if not all(isinstance(row, dict) for row in rows):
        return {"error": _PRESET_OUTPUT_ERROR}
    import math
    projected = [
        {key: _mask_value(key, row[key], tokens) for key in fields
         if key in row and type(row[key]) in (str, int, float, bool, type(None))
         and (type(row[key]) is not float or math.isfinite(row[key]))}
        for row in rows
    ]
    return {"rows": projected, "shown": len(projected)}



def run_preset(name="", params=None) -> dict:
    """Без name — список пресетов; с name — выполнить: kind диктует инструмент, args —
    зашитые аргументы, снаружи подставляются ТОЛЬКО ключи из params_allowed."""
    presets = load_presets()
    if not name:
        return {"presets": [{"name": k, "kind": v.get("kind"),
                             "description": v.get("description", ""),
                             "mode": v.get("mode", "user"),
                             "params_allowed": v.get("params_allowed", [])}
                            for k, v in sorted(presets.items())]}
    if name not in presets:
        return {"error": "пресет '%s' не найден; есть: %s" % (name, ", ".join(sorted(presets)) or "(пусто)")}
    p = presets[name]
    kind = p.get("kind", "")
    if kind not in _PRESET_KINDS:
        return {"error": "пресет '%s': kind '%s' не из %s" % (name, kind, sorted(_PRESET_KINDS))}
    allowed = set(p.get("params_allowed", []))
    extra = {k: v for k, v in (params or {}).items()}
    illegal = sorted(set(extra) - allowed)
    if illegal:
        return {"error": "пресет '%s': параметры %s не разрешены (params_allowed=%s)"
                         % (name, illegal, sorted(allowed))}
    mode = p.get("mode", "user")
    if "output_fields" not in p:
        return _execute_preset(p, kind, extra)

    fields = p["output_fields"]
    if (kind == "call" or mode != "user" or not isinstance(fields, list)
        or not 1 <= len(fields) <= 128
        or not all(isinstance(field, str) and _PRESET_OUTPUT_KEY.fullmatch(field) for field in fields)
        or len(set(fields)) != len(fields)):
        return {"error": "output_fields: нужен список точных имён столбцов, только пользовательский табличный пресет."}
    tokens = _mask_tokens()
    if not tokens:
        return {"error": "output_fields: маскирование отключено; выдача запрещена."}
    try:
        result = _execute_preset(p, kind, extra, strict_table=True)
        return _project_preset_rows(result, fields, tokens)
    except Exception:  # an upstream error can contain connection/request details; do not emit it
        return {"error": _PRESET_OUTPUT_ERROR}


def _execute_preset(p, kind, extra, *, strict_table=False):
    args = dict(p.get("args", {}))
    mode = p.get("mode", "user")
    user = p.get("user", "")
    strict = {"strict_table": True} if strict_table else {}
    if kind == "query":
        qp = dict(args.get("params", {}))
        qp.update(extra)
        return debug_query(args.get("text", ""), params=qp, user=user, mode=mode,
                           top=args.get("top", 0))
    if kind == "report":
        rp = dict(args.get("params", {}))
        rp.update(extra)
        return debug_report(args.get("report", ""), variant=args.get("variant", ""),
                            params=rp, filters=args.get("filters", []),
                            user=user, mode=mode, top=args.get("top", 0))
    if kind == "read":
        # плейсхолдер {Ключ} в OData-фильтре подставляется как ЭКРАНИРОВАННЫЙ литерал —
        # значение не может расширить условие (защита от инъекции в $filter, инвариант 7).
        flt = args.get("filter", "")
        for k, v in extra.items():
            flt = flt.replace("{%s}" % k, _odata_literal(v))
        return odata_read(args.get("entity", ""), filter=flt, select=args.get("select", ""),
                          top=args.get("top", 0), order=args.get("order", ""), user=user, **strict)
    if kind == "virtual":
        vp = dict(args.get("params", {}))
        vp.update(extra)
        return odata_virtual(args.get("register", ""), args.get("function", "Balance"),
                             params=vp, select=args.get("select", ""),
                             top=args.get("top", 0), user=user, **strict)
    call_args = list(args.get("args", []))
    for k, v in extra.items():
        call_args = [v if a == "{%s}" % k else a for a in call_args]
    return debug_call(args.get("method", ""), args=call_args, user=user, mode=mode)


# ── регистрация MCP ───────────────────────────────────────────────────────────

try:
    from mcp.server.fastmcp import FastMCP

    load_dotenv_defaults()
    mcp = FastMCP("onec-data")

    @mcp.tool()
    def data_health(user: str = "") -> dict:
        """Самопроверка слоя данных: доступность отладочного сервиса ai_debug, версия
        расширения, ПОД КЕМ выполняется сеанс, разрешён ли привилегированный режим на базе.
        Начинай отладочную сессию с этого вызова. Read-only."""
        return debug_health(user)

    @mcp.tool()
    def data_metadata(mask: str = "", entity: str = "", user: str = "") -> dict:
        """L1: сущности OData живой базы. Без entity — список имён (mask — фильтр по
        подстроке, напр. 'ТоварыНаСкладах'); с entity — свойства сущности (имя/тип).
        Для структуры КОДА используй onec-code; это — структура ДАННЫХ live-базы."""
        return odata_metadata(mask=mask, entity=entity, user=user)

    @mcp.tool()
    def data_read(entity: str, filter: str = "", select: str = "", top: int = 0,
                  skip: int = 0, order: str = "", expand: str = "", user: str = "") -> dict:
        """L2: чтение сущности OData под пользователем user (RLS честный): Catalog_…,
        Document_…, InformationRegister_…, AccumulationRegister_… . filter/select/order —
        синтаксис OData v3 ($filter: Поле eq 'Значение'). Ответ лимитирован и маскирован.
        Read-only."""
        return odata_read(entity, filter=filter, select=select, top=top, skip=skip,
                          order=order, expand=expand, user=user)

    @mcp.tool()
    def data_virtual(register: str, function: str, params: dict | None = None,
                     select: str = "", top: int = 0, user: str = "") -> dict:
        """L2: виртуальная таблица регистра через OData-функцию: function = Balance |
        Turnovers | BalanceAndTurnovers | SliceLast | SliceFirst. params: {Period:
        '2026-07-01T00:00:00', Condition: "Склад_Key eq guid'…'"}. Read-only."""
        return odata_virtual(register, function, params=params, select=select, top=top, user=user)

    @mcp.tool()
    def data_query(text: str, params: dict | None = None, user: str = "",
                   mode: str = "user", top: int = 0) -> dict:
        """L3: ПРОИЗВОЛЬНЫЙ текст запроса 1С (соединения, виртуальные таблицы с
        параметрами, ВТ) через расширение ai_debug — от имени user. mode='user' — RLS
        честный (отладка «что видит пользователь»); mode='privileged' — эталон «всё»
        (только если разрешено настройками расширения на базе; тест-контур). Параметры:
        примитивы; даты ISO-строкой; ссылки {"ref":"Справочник.Номенклатура","uuid":"…"};
        перечисления {"enum":"Перечисление.СтавкиНДС","value":"НДС20"}. Read-only."""
        return debug_query(text, params=params, user=user, mode=mode, top=top)

    @mcp.tool()
    def data_report(report: str, variant: str = "", params: dict | None = None,
                    filters: list | None = None, user: str = "", mode: str = "user",
                    top: int = 0) -> dict:
        """L3: сформировать СКД-отчёт конфигурации/расширения как ПОЛЬЗОВАТЕЛЬ его видит:
        report — имя отчёта, variant — вариант настроек (пусто = основной), params —
        параметры СКД, filters — [{field, kind, value}] (kind: Равно/ВСписке/Содержит/
        Больше/Меньше…). Результат — плоская таблица значений. Сценарий S2 «почему отчёт
        пустой»: выполни под пользователем инцидента, затем privileged — сравни. Read-only."""
        return debug_report(report, variant=variant, params=params, filters=filters,
                            user=user, mode=mode, top=top)

    @mcp.tool()
    def data_settings(what: str, names: list | None = None, params: dict | None = None,
                      target_user: str = "", user: str = "", mode: str = "user") -> dict:
        """L3: настройки, влияющие на поведение: what = constants (значения констант по
        именам) | functional_options (ФО, в т.ч. с параметрами через params) |
        user_settings (хранилища настроек: names=[КлючОбъекта|КлючНастроек], target_user)
        | access (роли ИБ + группы доступа БСП пользователя target_user). Read-only.
        ВАЖНО: target_user ≠ себе (чужие настройки/роли) требует АДМИН-учётки в user или
        mode=privileged — иначе платформа откажет по правам (вернётся ошибка 400)."""
        return debug_settings(what, names=names, params=params, target_user=target_user,
                              user=user, mode=mode)

    @mcp.tool()
    def data_call(method: str, args: list | None = None, user: str = "", mode: str = "user") -> dict:
        """L3: дёрнуть экспортный МЕТОД ПОЛУЧЕНИЯ ДАННЫХ 'ОбщийМодуль.Функция' (например,
        API цены/остатка/заполнения) с контрольными аргументами — проверить, что вернёт
        код под конкретным пользователем. Разрешены ТОЛЬКО методы из whitelist расширения
        (aidbg_Настройки.РазрешенныеМетоды на базе); остальное сервер отклоняет."""
        return debug_call(method, args=args, user=user, mode=mode)

    @mcp.tool()
    def data_rls_probe(users: list, query_text: str = "", params: dict | None = None,
                       entity: str = "", filter: str = "", top: int = 50) -> dict:
        """S3/S7: одна выборка под НЕСКОЛЬКИМИ пользователями (строго mode=user) —
        матрица «кто сколько видит» + вердикт, влияет ли RLS. users — alias'ы учёток из
        ONEC_DATA_USERS (добавь туда исследуемых пользователей). query_text → через
        ai_debug; либо entity(+filter) → через OData без доработок. Read-only."""
        return rls_probe(users, query_text=query_text, params=params, entity=entity,
                         filter=filter, top=top)

    @mcp.tool()
    def data_preset(name: str = "", params: dict | None = None) -> dict:
        """S9: преднастроенные выборки/отчёты/вызовы («дежурные проверки») из файла
        ONEC_DATA_PRESETS. Без name — список с описаниями; с name — выполнить, подставив
        только разрешённые параметры (params_allowed). Режим/пользователь запинены в
        пресете. Read-only."""
        return run_preset(name, params=params)

    if __name__ == "__main__":
        # транспорт: stdio (локальный Claude Code) | sse | streamable-http (docker-центр)
        _t = os.environ.get("MCP_TRANSPORT", "stdio")
        mcp.run(transport="sse" if _t == "sse"
                else "streamable-http" if _t == "streamable-http" else "stdio")
except ImportError:  # pragma: no cover — модуль импортируем без пакета mcp (для тестов)
    mcp = None
