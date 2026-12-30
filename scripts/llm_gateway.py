#!/usr/bin/env python3
"""Шлюз агента к внешней модели с обезличиванием ПДн (OpenCode, Claude Code и другие).

Схема: агент шлёт запрос на http://127.0.0.1:<порт>/v1 -> шлюз обезличивает все тексты запроса (depersonalize.py)
-> отправляет провайдеру -> в ответе (в том числе в потоке и в аргументах вызова функций) возвращает настоящие
значения вместо меток; секреты в аргументах остаются метками (LLM_GATEWAY_SECRET_ARGS). Ключ провайдера держит только шлюз, агент его не видит.

Протоколы: OpenAI-совместимый /v1/chat/completions и Anthropic /v1/messages (+ локальные /v1/models и
/v1/messages/count_tokens, в провайдер не уходят). Провайдер должен поддерживать протокол, которым говорит агент.
Закрывается при сбое: если фильтр нашёл секрет/утечку, запрос НЕ уходит, агент получает понятную ошибку.
Только текст: картинки, звук, файлы и встроенные инструменты провайдера (поиск, выполнение кода) блокируются.
Разрешены только модели из LLM_GATEWAY_MODELS.

Запуск:  python llm_gateway.py [--env-file .env] [--port 8787] [--level standard] [--dict словарь.json]
Настройки (переменные окружения; недостающие берутся из файла --env-file):
  LLM_GATEWAY_UPSTREAM   адрес API провайдера с /v1, например https://provider.example/v1 (обязательно)
  LLM_GATEWAY_API_KEY    ключ провайдера (обязательно; только в окружении или .env, не в репозитории)
  LLM_GATEWAY_MODELS     разрешённые модели через запятую (обязательно)
  LLM_GATEWAY_SYSTEM     keep (по умолчанию) | to_user: для провайдера, который отвергает поле system в /v1/messages,
                         системный текст уходит первым блоком сообщения пользователя в обёртке <system>
  LLM_GATEWAY_PORT, LLM_GATEWAY_TOKEN (необязательный общий токен клиента), LLM_GATEWAY_DICT,
  LLM_GATEWAY_TRANSPORT  urllib (по умолчанию) | curl: канал закреплён | auto: при ошибке сертификата в Python переходит на curl.
  LLM_GATEWAY_SECRETS    block (по умолчанию) | mask: секрет в метку [СЕКРЕТ_N], значение остаётся в шлюзе и возвращается
                         в тексте ответа, но не в аргументах инструментов
  LLM_GATEWAY_SECRET_ARGS  где секрет в аргументах всё же раскрыть: инструмент.поле:поле_получателя=шаблон, через «;»,
                         например Write.content:file_path=D:/work/app/*.ini
Журнал: ~/.llm_gateway/gateway.log (только метаданные: модель, размеры, счётчики по видам ПДн, причины блокировок).
Не защищает от целенаправленной кражи: цель - случайные утечки и ошибки агента. Описание: docs/LLM_GATEWAY.md.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import http.client
import hmac
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
import depersonalize as dp



class Opts:
    """Настройки одного шлюза (build_server): у каждого экземпляра свои, без глобальных переменных."""

    def __init__(self, models=(), system: str = "keep", secrets: str = "block", dump: str | None = None, audit=None,
                 secret_args=()):
        self.models, self.system, self.secrets, self.dump = tuple(models), system, secrets, dump
        self.secret_args = tuple(secret_args)     # правила SecretArg: где секрет в аргументах инструмента можно раскрыть
        self.audit = audit                 # audit(rec, payload, mp): свой журнал до отправки; исключение = запрос не уходит


ALLOWED_FIELDS = ("model", "messages", "stream", "stream_options", "temperature", "top_p", "max_tokens",
                  "max_completion_tokens", "tools", "tool_choice", "parallel_tool_calls", "stop", "seed",
                  "presence_penalty", "frequency_penalty", "reasoning_effort", "response_format", "n")
MAX_BODY = 16 * 1024 * 1024
HOLD_MAX = 40                      # длиннее самой длинной метки [КЛАСС_N]: дальше "[" считаем обычным текстом
LOG_DIR = Path.home() / ".llm_gateway"


class Blocked(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


# ------------------------------------------------------------------ настройки

def load_cfg(env_file: str | None = None) -> dict:
    """Переменные LLM_GATEWAY_*: из окружения, недостающие из файла env_file (строки КЛЮЧ=значение)."""
    cfg = {k: v for k, v in os.environ.items() if k.startswith("LLM_GATEWAY_")}
    if env_file:
        for line in Path(env_file).read_text(encoding="utf-8-sig").splitlines():
            m = re.match(r"\s*(LLM_GATEWAY_[A-Z_]+)\s*=\s*(.*)$", line)
            if m and m.group(1) not in cfg:
                cfg[m.group(1)] = re.split(r"\s+#", m.group(2))[0].strip().strip('"').strip("'")
    return cfg


# ------------------------------------------------------------------ фильтр

# Служебные слова договоров: эвристика фильтра принимает их за фамилии (особенно рядом с инициалами в строке подписей).
# Прячем под нейтральные метки до фильтра и возвращаем после. Свои слова (товары, должности): --safe-words файл (слово в строке).
MASK_NOTE = ("Важно: в данных встречаются метки вида [ЧЕЛОВЕК_1], [ОРГ_2] — это обезличенные имена и названия. "
             "Это не ошибка. Не придумывай и не подставляй настоящие имена: в ответе пиши метки дословно, "
             "как они стоят в данных (например, «[ОРГ_3] — 69 320»). Разные метки — разные лица. "
             "Метки [СЕКРЕТ_N] в аргументах инструментов не раскрываются: не перезаписывай строки файлов с ними.")

MASK_NOTE_J = json.dumps(MASK_NOTE, ensure_ascii=False)[1:-1]     # как подсказка выглядит в отправленном JSON

SAFE_DEFAULT = ("Покупатель", "Поставщик", "Заказчик", "Исполнитель", "Подрядчик", "Арендатор", "Арендодатель", "Продавец",
                "Лизингополучатель", "Лизингодатель", "Субподрядчик", "Генподрядчик", "Принципал", "Агент")


def _letters(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(97 + r) + s
    return s


SECRET_LABEL = "[СЕКРЕТ_"


class Shield:
    def __init__(self, dictionary=None, level: str = "standard", ner: str = "off", safe_words=(), opts: Opts | None = None):
        self.dictionary, self.level, self.ner = dictionary, level, ner
        self.opts = opts or Opts()
        stems: set = set()
        for w in (*SAFE_DEFAULT, *safe_words):                  # основа слова ловит падежи: Покупатель -> Покупателю, Продавец -> Продавца
            w = (w or "").strip()
            if not w:
                continue
            stems.add(w)
            if w[-1] in "ьй":
                stems.add(w[:-1])
            if w.endswith("ец"):
                stems.add(w[:-2] + "ц")
        words = sorted(stems, key=len, reverse=True)
        # окончание только кириллицей: «Продавец_<токен>» не должен целиком прятаться от детектора секретов
        self.safe_rx = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in words) + r")[а-яё]*", re.UNICODE) if words else None
        self.session = dp.Session()
        self.secrets: dict = {}            # [СЕКРЕТ_N] -> значение; только в памяти шлюза
        self.lock = threading.Lock()
        self.cache: dict = {}
        self.counts: dict = {}
        self.warnings: set = set()

    def _protect(self, text: str):
        if not self.safe_rx:
            return text, {}, ""
        table: dict = {}
        tag = "gw"
        while "{{" + tag in text:                  # заглушка не должна совпасть с текстом пользователя
            tag += "x"

        def sub(m):
            orig = m.group(0)
            for s, o in table.items():
                if o == orig:
                    return s
            s = "{{" + tag + _letters(len(table)) + "}}"
            table[s] = orig
            return s
        return self.safe_rx.sub(sub, text), table, tag

    def _mask_secrets(self, text: str) -> str:
        """Секреты в метки [СЕКРЕТ_N] (значение остаётся в карте шлюза, в ответе возвращается). Места берёт из find_secrets
        фильтра; секрет, место которого не определено (например тело приватного ключа), остаётся и блокирует запрос."""
        for _ in range(10):                                    # details фильтра ограничены 20 находками: повторяем до чистого
            det: list = []
            if not dp.find_secrets(text, "text", details=det):
                break
            starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n"]
            spans = [(starts[d["line"] - 1] + d["col"] - 1, d["len"]) for d in det if d.get("len") and d["line"] <= len(starts)]
            for name, rx in dp._TOKEN_RXS:
                if name != "приватный ключ":
                    spans += [(m.start(), m.end() - m.start()) for v in (text, dp._lat(text)) for m in rx.finditer(v)]
            spans = sorted({(s, n) for s, n in spans if n > 0 and s + n <= len(text)}, reverse=True)
            if not spans:
                break
            done_to = len(text) + 1
            for s, n in spans:                                  # с конца, перекрытия пропускаем
                if s + n > done_to:
                    continue
                val = text[s:s + n]
                label = next((k for k, v in self.secrets.items() if v == val), None)
                if label is None:
                    label = f"{SECRET_LABEL}{len(self.secrets) + 1}]"
                    self.secrets[label] = val
                text = text[:s] + label + text[s + n:]
                done_to = s
                self.counts["СЕКРЕТ"] = self.counts.get("СЕКРЕТ", 0) + 1
        return text

    def clean(self, text: str) -> str:
        if not text or not text.strip():
            return text
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()
        hit = self.cache.get(h)
        if hit is not None:
            return hit
        if self.opts.secrets == "mask":
            with self.lock:
                text = self._mask_secrets(text)
        protected, table, tag = self._protect(text)
        with self.lock:
            res = dp.depersonalize(protected, level=self.level, kind="text", data_class="documents",
                                   dictionary=self.dictionary, session=self.session, ner=self.ner, timeout=60)
        if not res.ok:
            raise Blocked(res.reason or "blocked", ", ".join(str(x) for x in (res.leaks or [])[:10]))
        if table:
            res.clean = re.sub(r"\{\{" + tag + r"[a-z]+\}\}", lambda m: table.get(m.group(0), m.group(0)), res.clean)
            if dp.find_secrets(res.clean, "text"):     # контроль окончательного текста: защищённые слова вернулись на место
                raise Blocked("secret:после защищённых слов")
        if res.review:                       # предупреждение фильтра (напр. имена только эвристикой), не блок: в журнал
            self.warnings.update((res.report or {}).get("warnings") or [])
        for k, v in ((res.report or {}).get("counts") or {}).items():
            self.counts[k] = self.counts.get(k, 0) + int(v)
        self.cache[h] = res.clean
        return res.clean

    def maps(self, sent: str | None = None):
        """Карта для ответа: только метки, ушедшие в этом запросе (агент шлёт историю целиком, связность не теряется).
        Метку, которую модель выдумала или взяла не из этого запроса, шлюз не раскрывает.
        -> (карта для текста, карта для JSON аргументов инструментов: без секретов)."""
        mp = {**self.session.mapping(), **self.secrets}
        if sent is not None:
            mp = {k: v for k, v in mp.items() if k in sent}
        return mp, {k: json.dumps(v, ensure_ascii=False)[1:-1] for k, v in mp.items() if not k.startswith(SECRET_LABEL)}


class Shields:
    """Свой фильтр, карта замен и кэш на каждого пользователя: метки одного человека не видны другому."""

    def __init__(self, dictionary=None, level: str = "standard", ner: str = "off", safe_words=(), opts: Opts | None = None):
        self.dictionary, self.level, self.ner, self.safe_words = dictionary, level, ner, tuple(safe_words)
        self.opts = opts or Opts()
        self._by, self._mu = {}, threading.Lock()

    def get(self, user: str) -> Shield:
        with self._mu:
            if user not in self._by:
                self._by[user] = Shield(self.dictionary, self.level, self.ner, self.safe_words, self.opts)
            return self._by[user]


class Auth:
    """tokens: {имя: токен}. Пусто и нет общего токена: локальный режим без проверки (только 127.0.0.1)."""

    def __init__(self, tokens=None, single: str = ""):
        self.tokens = dict(tokens or {})
        self.single = single

    def required(self) -> bool:
        return bool(self.tokens or self.single)

    def check(self, header: str):
        bearer = header[7:] if header and header.startswith("Bearer ") else ""
        if self.tokens:
            for name, tok in self.tokens.items():
                if bearer and hmac.compare_digest(bearer.encode(), tok.encode()):
                    return name
            return None
        if self.single:
            return "local" if bearer and hmac.compare_digest(bearer.encode(), self.single.encode()) else None
        return "local"


NUM_FIELDS = ("temperature", "top_p", "top_k", "max_tokens", "max_completion_tokens", "seed", "presence_penalty",
              "frequency_penalty", "n")
BOOL_FIELDS = ("stream", "parallel_tool_calls")


IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$.:\-]{0,127}")     # идентификатор: не несёт e-mail, телефон, ФИО


def _check_id(v, what: str):
    """id вызова и имя инструмента уходят как есть: только идентификатор, иначе запрос не уходит."""
    if v is None:
        return None
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_$.:\-]{1,128}", v):   # id провайдера бывает и с цифры
        raise Blocked("bad_" + what)
    return v


def _clean_key(k, shield: "Shield"):
    if not isinstance(k, str) or IDENT.fullmatch(k):
        return k
    if shield.clean(k) != k:                      # ключ менять нельзя (сломает схему или аргументы): не отправляем
        raise Blocked("pdn_in_key")
    return k


def _clean_strings(v, shield: "Shield", skip=("name", "type")):
    """Каждая строка и ключ структуры через фильтр (описания инструментов, схемы, stop).
    skip: значения-идентификаторы (имя, тип) уходят как есть, только если это идентификатор."""
    if isinstance(v, str):
        return shield.clean(v)
    if isinstance(v, list):
        return [_clean_strings(x, shield, skip) for x in v]
    if isinstance(v, dict):
        return {_clean_key(k, shield): x if k in skip and isinstance(x, str) and IDENT.fullmatch(x)
                else _clean_strings(x, shield, skip) for k, x in v.items()}
    return v


def _clean_params(out: dict, shield: "Shield") -> None:
    """Всё, кроме model и messages, уходит провайдеру: числа и флаги проверяем по типу, остальное через фильтр."""
    for k in list(out):
        v = out[k]
        if k in ("model", "messages"):
            continue
        if k in NUM_FIELDS:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise Blocked("bad_param", k)
        elif k in BOOL_FIELDS:
            if not isinstance(v, bool):
                raise Blocked("bad_param", k)
        else:
            out[k] = _clean_strings(v, shield)


def transform_request(body: dict, shield: Shield) -> dict:
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        raise Blocked("bad_request", "нет messages")
    model = body.get("model")
    if model not in shield.opts.models:
        raise Blocked("model_not_allowed")          # имя модели в журнал не пишем: в поле может быть что угодно
    out = {k: body[k] for k in ALLOWED_FIELDS if k in body}
    for t in body.get("tools") or []:
        if not isinstance(t, dict) or t.get("type") != "function":
            raise Blocked("builtin_tool_blocked", str((t or {}).get("type") if isinstance(t, dict) else t)[:40])
    _clean_params(out, shield)
    msgs = []
    for m in body["messages"]:
        if not isinstance(m, dict) or m.get("role") not in ("system", "developer", "user", "assistant", "tool"):
            raise Blocked("bad_message")
        nm: dict = {"role": m["role"]}
        c = m.get("content")
        if isinstance(c, str):
            nm["content"] = shield.clean(c)
        elif isinstance(c, list):
            parts = []
            for p in c:
                if not isinstance(p, dict) or p.get("type") != "text":
                    raise Blocked("non_text_part_blocked", str(p.get("type") if isinstance(p, dict) else p)[:40])
                parts.append({"type": "text", "text": shield.clean(p.get("text") or "")})
            nm["content"] = parts
        elif c is None:
            nm["content"] = None
        else:
            raise Blocked("bad_content")
        if m.get("tool_calls"):
            calls = []
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                a = fn.get("arguments") or ""
                try:                                   # JSON разбираем и чистим по значениям: синтаксис аргументов цел
                    a = json.dumps(_clean_strings(json.loads(a), shield, skip=()), ensure_ascii=False)
                except ValueError:
                    a = shield.clean(a)
                calls.append({"id": _check_id(tc.get("id"), "tool_id"), "type": "function",
                              "function": {"name": _check_id(fn.get("name"), "tool_name"), "arguments": a}})
            nm["tool_calls"] = calls
        if m.get("tool_call_id"):
            nm["tool_call_id"] = _check_id(m["tool_call_id"], "tool_id")
        msgs.append(nm)
    if any(re.search(r"\[[А-ЯЁA-Z_]+_\d+\]", json.dumps(m, ensure_ascii=False)) for m in msgs):
        for m in msgs:
            if m["role"] in ("system", "developer") and isinstance(m.get("content"), str):
                m["content"] += "\n\n" + MASK_NOTE
                break
        else:
            msgs.insert(0, {"role": "system", "content": MASK_NOTE})
    out["messages"] = msgs
    return out


# Протокол Anthropic (/v1/messages): нужен Claude Code / Claude Desktop. Некоторые совместимые провайдеры отвергают
# поле system («System message must be at the beginning»): для них LLM_GATEWAY_SYSTEM=to_user переносит его в начало
# первого сообщения пользователя вместе со вставками role=system посреди диалога. В keep (по умолчанию) system и такие
# вставки остаются на своих местах: блоки, порядок и cache_control те же, меняется только текст.
ANTH_FIELDS = ("model", "max_tokens", "messages", "tool_choice", "stream", "temperature", "top_p", "top_k", "stop_sequences")


def _texts(blocks, where: str) -> list:
    if isinstance(blocks, str):
        return [blocks]
    out = []
    for b in blocks or []:
        if not isinstance(b, dict) or b.get("type") != "text":
            raise Blocked("non_text_part_blocked", f"{where}: {b.get('type') if isinstance(b, dict) else b}"[:60])
        out.append(b.get("text") or "")
    return out


def _system_blocks(blocks, shield: Shield, service: bool = False) -> list:
    """Блоки system по одному: текст через фильтр, из метаданных только cache_control с известными значениями.
    service: в сообщениях role=system агент шлёт и служебные блоки (tool_addition, tool_removal)."""
    if not isinstance(blocks, list):
        raise Blocked("bad_content")
    out = []
    for b in blocks:
        t = b.get("type") if isinstance(b, dict) else None
        if t == "text":
            nb = {"type": "text", "text": shield.clean(_texts([b], "system")[0])}
            cc = b.get("cache_control")
            if isinstance(cc, dict) and cc.get("type") == "ephemeral":
                nb["cache_control"] = {"type": "ephemeral", **({"ttl": cc["ttl"]} if cc.get("ttl") in ("5m", "1h") else {})}
            out.append(nb)
        elif service and t in ("tool_addition", "tool_removal"):
            out.append(_clean_strings(b, shield))
        else:
            raise Blocked("non_text_part_blocked", f"system: {t}"[:60])
    return out


def transform_anthropic(body: dict, shield: Shield) -> dict:
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        raise Blocked("bad_request", "нет messages")
    if body.get("model") not in shield.opts.models:
        raise Blocked("model_not_allowed")
    out = {k: body[k] for k in ANTH_FIELDS if k in body}
    tools = []
    for t in body.get("tools") or []:
        if not isinstance(t, dict) or "input_schema" not in t or t.get("type") not in (None, "custom"):
            raise Blocked("builtin_tool_blocked", str(t.get("type") or t.get("name") if isinstance(t, dict) else t)[:40])
        tools.append({k: t[k] for k in ("name", "description", "input_schema") if k in t})
    if tools:
        out["tools"] = tools
    _clean_params(out, shield)
    msgs = []
    for m in body["messages"]:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant", "system"):
            raise Blocked("bad_message", str(m.get("role") if isinstance(m, dict) else type(m).__name__)[:30])
        if m["role"] == "system" and shield.opts.system != "to_user":
            c = m.get("content")
            msgs.append({"role": "system", "content": shield.clean(c) if isinstance(c, str) else _system_blocks(c, shield, True)})
            continue
        if m["role"] == "system":            # to_user: системные вставки агента посреди диалога уходят текстом пользователя
            c = m.get("content")              # служебные блоки (напр. tool_addition) передаём текстом: картинок тут не бывает
            parts = [c] if isinstance(c, str) else [b.get("text") or "" if isinstance(b, dict) and b.get("type") == "text"
                                                    else json.dumps(b, ensure_ascii=False) for b in c or []]
            txt = "\n\n".join(shield.clean(x) for x in parts if x)
            if txt:
                msgs.append({"role": "user", "content": [{"type": "text", "text": "<system>\n" + txt + "\n</system>"}]})
            continue
        c = m.get("content")
        blocks = [{"type": "text", "text": c}] if isinstance(c, str) else c
        if not isinstance(blocks, list):
            raise Blocked("bad_content")
        nb = []
        for b in blocks:
            t = b.get("type") if isinstance(b, dict) else None
            if t == "text":
                nb.append({"type": "text", "text": shield.clean(b.get("text") or "")})
            elif t in ("thinking", "redacted_thinking"):
                continue                     # рассуждения модели назад не шлём: у совместимых провайдеров подпись пустая
            elif t == "tool_use":
                nb.append({"type": "tool_use", "id": _check_id(b.get("id"), "tool_id"), "name": _check_id(b.get("name"), "tool_name"),
                           "input": _clean_strings(b.get("input") or {}, shield, skip=())})
            elif t == "tool_result":
                r = {"type": "tool_result", "tool_use_id": _check_id(b.get("tool_use_id"), "tool_id"),
                     "content": [{"type": "text", "text": shield.clean(x)} for x in _texts(b.get("content"), "tool_result")]}
                if b.get("is_error"):
                    r["is_error"] = True
                nb.append(r)
            else:
                raise Blocked("non_text_part_blocked", str(t)[:40])
        if nb:
            msgs.append({"role": m["role"], "content": nb})
    merged: list = []
    for m in msgs:                           # соседние сообщения одной роли склеиваем: вставки system дают два user подряд
        if merged and merged[-1]["role"] == m["role"] != "system":
            merged[-1]["content"] += m["content"]
        else:
            merged.append(m)
    msgs = merged
    note = MASK_NOTE if re.search(r"\[[А-ЯЁA-Z_]+_\d+\]", json.dumps(msgs, ensure_ascii=False)) else ""
    src = body.get("system")
    if shield.opts.system == "to_user":
        system = "\n\n".join([shield.clean(x) for x in _texts(src, "system") if x] + ([note] if note else []))
        if system:
            if not msgs or msgs[0]["role"] != "user":
                msgs.insert(0, {"role": "user", "content": []})
            msgs[0]["content"].insert(0, {"type": "text", "text": "<system>\n" + system + "\n</system>"})
    elif src is not None and not isinstance(src, str):
        out["system"] = _system_blocks(src, shield) + ([{"type": "text", "text": note}] if note else [])   # после cache_control клиента
    elif src or note:
        out["system"] = "\n\n".join(x for x in (shield.clean(src or ""), note) if x)
    out["messages"] = msgs
    return out


class SecretArg:
    """Разрешение раскрыть секрет в аргументах: инструмент.поле:поле_получателя=шаблон. Всё остальное остаётся меткой."""
    RX = re.compile(r"([A-Za-z0-9_:\-]+)\.([A-Za-z0-9_\-]+):([A-Za-z0-9_\-]+)=(.+)")

    def __init__(self, rule: str):
        m = self.RX.fullmatch(rule.strip())
        if not m or m.group(2) == m.group(3) or not m.group(4).strip("*?/\\ "):
            raise SystemExit("LLM_GATEWAY_SECRET_ARGS: нужно инструмент.поле:поле_получателя=шаблон с известным получателем, а не " + repr(rule))
        self.tool, self.field, self.to, self.pattern = m.group(1), m.group(2), m.group(3), m.group(4).strip().replace("\\", "/")

    def allows(self, args: dict) -> bool:
        v = args.get(self.to)
        v = v.replace("\\", "/") if isinstance(v, str) else ""
        return ".." not in v.split("/") and fnmatch.fnmatchcase(v, self.pattern)


def restore_args(name, raw: str, mp: dict, mpj: dict, rules=()) -> str:
    """JSON аргументов инструмента: ПДн раскрываются, секреты остаются метками, кроме поля и получателя из правила.
    Недописанный или не разобранный JSON: секреты не раскрываются."""
    out = dp.restore(raw, mpj)
    own = [r for r in rules if r.tool == name]
    if not own or SECRET_LABEL not in raw:
        return out
    try:
        src, args = json.loads(raw), json.loads(out)
    except ValueError:
        return out
    if not isinstance(src, dict):
        return out
    fields = {r.field for r in own if r.allows(args) and isinstance(src.get(r.field), str)}
    return json.dumps({**args, **{f: dp.restore(src[f], mp) for f in fields}}, ensure_ascii=False) if fields else out


def restore_anthropic(obj: dict, mp: dict, mpj: dict, rules=()) -> dict:
    for b in obj.get("content") or []:
        for f in ("text", "thinking"):
            if isinstance(b.get(f), str):
                b[f] = dp.restore(b[f], mp)
        if b.get("type") == "tool_use" and "input" in b:
            b["input"] = json.loads(restore_args(b.get("name"), json.dumps(b["input"], ensure_ascii=False), mp, mpj, rules))
    return obj


INCOMPLETE = "Поток провайдера оборвался до завершения: ответ неполный, исход неизвестен. Незавершённый вызов инструмента не выполняйте."


def whole_lines(lines, rec: dict):
    """Строки ответа; сбой чтения у провайдера = конец потока: дальше шлюз сообщит клиенту, что ответ неполный."""
    try:
        yield from lines
    except (OSError, http.client.HTTPException) as e:
        rec["reason"] = "upstream_" + type(e).__name__


class AnthropicStreamRestorer:
    """События SSE Anthropic: метку на стыке кусков придерживаем; хвост выдаём отдельным delta перед content_block_stop.
    Аргументы инструмента из правил SecretArg копим целиком: поле и получатель известны только в конце."""
    FIELD = {"text_delta": "text", "thinking_delta": "thinking", "input_json_delta": "partial_json"}

    def __init__(self, mp: dict, mpj: dict, rules=()):
        self.mp, self.mpj, self.hold, self.rules, self.whole = mp, mpj, {}, rules, {}
        self.done = self.broken = False                   # done: был message_stop или ошибка провайдера; broken: сообщили об обрыве

    def event(self, obj: dict) -> list:
        t, idx = obj.get("type"), obj.get("index")
        if self.done:                                     # после последнего события или ошибки вызов уже не продолжается
            return []
        if t in ("message_stop", "error"):                # хвосты до последнего события: после него клиент не читает
            cut, out = self._close()
            self.done = True
            return out + (self._incomplete() if cut and t == "message_stop" else [obj])
        if t == "content_block_start" and isinstance(obj.get("content_block"), dict):   # начальное содержимое блока
            cb = obj["content_block"]
            for f, dtype in (("text", "text_delta"), ("thinking", "thinking_delta")):
                if isinstance(cb.get(f), str) and cb[f]:          # хвост-метка продолжится в дельтах: через тот же буфер
                    emit, held = split_hold(cb[f])
                    self.hold[idx] = (dtype, held)
                    cb[f] = dp.restore(emit, self.mp)
            if cb.get("type") == "tool_use" and "input" in cb:
                restore_anthropic({"content": [cb]}, self.mp, self.mpj, self.rules)
                if any(r.tool == cb.get("name") for r in self.rules):
                    self.whole[idx] = cb["name"]
        if t == "content_block_delta":
            d = obj.get("delta") or {}
            f = self.FIELD.get(d.get("type"))
            if f == "partial_json" and idx in self.whole and isinstance(d.get(f), str):
                self.hold[idx] = (d["type"], self.hold.get(idx, ("", ""))[1] + d[f])
                return []
            if f and isinstance(d.get(f), str):
                emit, held = split_hold(self.hold.get(idx, ("", ""))[1] + d[f])
                self.hold[idx] = (d["type"], held)
                d[f] = dp.restore(emit, self.mpj if f == "partial_json" else self.mp)
        elif t == "content_block_stop":
            return self._tail(idx) + [obj]
        return [obj]

    def flush(self) -> list:
        """Конец потока: без message_stop и ошибки провайдера это обрыв."""
        out = self._close()[1]
        return out if self.done else out + self._incomplete()

    def _close(self):
        """Блоки без content_block_stop: хвост текста отдаём, аргументы инструмента нет (вызов не завершён). -> (были ли аргументы, события)."""
        args = [i for i, (dtype, held) in self.hold.items() if held and dtype == "input_json_delta"]
        for i in args:
            del self.hold[i]
        return bool(args), [o for i in list(self.hold) for o in self._tail(i)]

    def _incomplete(self) -> list:
        self.broken = True
        return [{"type": "error", "error": {"type": "api_error", "message": INCOMPLETE}}]

    def _tail(self, idx) -> list:
        dtype, held = self.hold.pop(idx, ("", ""))
        if not held:
            return []
        f = self.FIELD[dtype]
        tail = restore_args(self.whole.get(idx), held, self.mp, self.mpj, self.rules) if f == "partial_json" else dp.restore(held, self.mp)
        return [{"type": "content_block_delta", "index": idx, "delta": {"type": dtype, f: tail}}]


# ------------------------------------------------------------------ обратная подстановка

def split_hold(buf: str):
    """Хвост, который может быть началом метки «[КЛАСС_N]», придерживаем до следующего куска."""
    i = buf.rfind("[")
    if i != -1 and "]" not in buf[i:] and len(buf) - i <= HOLD_MAX:
        return buf[:i], buf[i:]
    return buf, ""


class StreamRestorer:
    def __init__(self, mp: dict, mpj: dict, rules=()):
        self.mp, self.mpj, self.hold, self.rules, self.whole = mp, mpj, {}, rules, {}
        self.done = self.broken = False                   # done: был [DONE] или ошибка провайдера; broken: сообщили об обрыве
        self.open, self.closed = set(), set()             # варианты ответа без finish_reason и с ним

    def _tail(self, key, held: str) -> str:
        return restore_args(self.whole.get(key), held, self.mp, self.mpj, self.rules)

    def _feed(self, key, text: str, args: bool = False) -> str:
        buf = self.hold.get(key, "") + text
        if key in self.whole:                             # инструмент из правил SecretArg: аргументы копим до конца вызова
            self.hold[key] = buf
            return ""
        emit, held = split_hold(buf)
        self.hold[key] = held
        return dp.restore(emit, self.mpj if args else self.mp)

    def flush(self, done: bool = False) -> list:
        """Придержанные хвосты отдельными кусками. done: пришёл [DONE], хотя finish_reason не было. Иначе это обрыв:
        хвост текста отдаём, аргументы инструмента нет (вызов не завершён)."""
        self.done, cut = self.done or done, False
        out = []
        for key, held in self.hold.items():
            if not held:
                continue
            if key[1] == "tool" and not done:
                cut = True
                continue
            if key[1] == "tool":
                d = {"tool_calls": [{"index": key[2], "function": {"arguments": self._tail(key, held)}}]}
            else:
                d = {key[1]: dp.restore(held, self.mp)}
            out.append({"choices": [{"index": key[0], "delta": d}]})
        self.hold.clear()
        if not cut and (self.done or (self.closed and not self.open)):
            return out
        self.broken = True
        return out + [{"error": {"type": "incomplete_stream", "message": INCOMPLETE}}]

    def chunk(self, obj: dict) -> dict:
        if self.done:                                     # после ошибки вызов уже не продолжается
            return {**obj, "choices": []}
        if obj.get("error"):                              # ошибка провайдера: вызов не завершён, даже если следом придёт [DONE]
            self.done = True
            self.hold = {k: v for k, v in self.hold.items() if k[1] != "tool"}
        for ch in obj.get("choices") or []:
            idx = ch.get("index", 0)
            d = ch.get("delta")
            if not isinstance(d, dict):
                d = {}
            for f in ("content", "reasoning_content", "reasoning"):
                if isinstance(d.get(f), str):
                    d[f] = self._feed((idx, f), d[f])
            for tc in d.get("tool_calls") or []:
                fn = tc.get("function") or {}
                if any(r.tool == fn.get("name") for r in self.rules):
                    self.whole[(idx, "tool", tc.get("index", 0))] = fn["name"]
                if isinstance(fn.get("arguments"), str):
                    fn["arguments"] = self._feed((idx, "tool", tc.get("index", 0)), fn["arguments"], True)
            if idx not in self.closed:                    # после finish_reason бывают пустые куски со статистикой
                self.open.add(idx)
            if ch.get("finish_reason"):
                self.open.discard(idx)
                self.closed.add(idx)
                for key in [k for k in self.hold if k[0] == idx]:
                    held = self.hold.pop(key)
                    if not held:
                        continue
                    if key[1] == "tool":
                        tail = self._tail(key, held)
                        for tc in d.get("tool_calls") or []:
                            if tc.get("index", 0) == key[2]:
                                fn = tc.setdefault("function", {})
                                fn["arguments"] = (fn.get("arguments") or "") + tail
                                break
                        else:
                            d["tool_calls"] = (d.get("tool_calls") or []) + [{"index": key[2], "function": {"arguments": tail}}]
                    else:
                        d[key[1]] = (d.get(key[1]) or "") + dp.restore(held, self.mp)
            if "delta" in ch or d:
                ch["delta"] = d
        return obj


def restore_response(obj: dict, mp: dict, mpj: dict, rules=()) -> dict:
    for ch in obj.get("choices") or []:
        m = ch.get("message") or {}
        for f in ("content", "reasoning_content", "reasoning"):
            if isinstance(m.get(f), str):
                m[f] = dp.restore(m[f], mp)
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            if isinstance(fn.get("arguments"), str):
                fn["arguments"] = restore_args(fn.get("name"), fn["arguments"], mp, mpj, rules)
    return obj


# ------------------------------------------------------------------ канал к провайдеру

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                                   # 3xx возвращается как ошибка, запрос никуда не уходит


_NO_REDIRECT = urllib.request.build_opener(_NoRedirectHandler)


class Upstream:
    def __init__(self, base: str, key: str, transport: str = "urllib"):
        self.base, self.key, self.transport = base.rstrip("/"), key, transport

    def post(self, path: str, payload: bytes):
        """-> (status, content_type, итератор строк тела). Для stream читаем построчно."""
        if self.transport in ("auto", "urllib"):
            try:
                return self._urllib(path, payload)
            except (ssl.SSLError, urllib.error.URLError) as e:
                reason = getattr(e, "reason", e)
                if self.transport == "auto" and isinstance(reason, ssl.SSLError):
                    self.transport = "curl"
                    sys.stderr.write("[llm_gateway] сертификат не принят Python, дальше через curl\n")
                else:
                    raise
        return self._curl(path, payload)

    def _urllib(self, path, payload):
        req = urllib.request.Request(self.base + path, data=payload, method="POST",
                                     headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"})
        try:
            r = _NO_REDIRECT.open(req, timeout=600)       # переадресацию не исполняем: ключ ушёл бы на чужой адрес
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", "application/json"), iter(e.read().splitlines(True))
        return r.status, r.headers.get("Content-Type", ""), iter(r.readline, b"")

    def _curl(self, path, payload):
        exe = shutil.which("curl.exe") or shutil.which("curl")
        if not exe:
            raise RuntimeError("curl не найден")
        fd, tmp = tempfile.mkstemp(prefix="hp_", suffix=".json")
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        cfg = f'header = "Authorization: Bearer {self.key}"\nheader = "Content-Type: application/json"\n'
        # -q первым: не читать .curlrc (там могут быть -L или прокси); без переадресации ключ не уйдёт на чужой адрес
        p = subprocess.Popen([exe, "-q", "-sS", "-N", "-i", "--max-redirs", "0", "-X", "POST", self.base + path, "-K", "-",
                              "--data-binary", "@" + tmp],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p.stdin.write(cfg.encode())
        p.stdin.close()
        status, ctype = 0, ""
        while True:                                   # заголовки; 1xx пропускаем
            line = p.stdout.readline()
            if not line:
                break
            s = line.decode("latin-1").strip()
            if s.startswith("HTTP/"):
                status, ctype = int(s.split()[1]), ""
            elif s == "":
                if status >= 200:
                    break
            elif s.lower().startswith("content-type:"):
                ctype = s.split(":", 1)[1].strip()
        if not status:
            err = p.stderr.read().decode("utf-8", "replace")[:300]
            os.unlink(tmp)
            raise RuntimeError("curl: " + err)

        def body():
            try:
                yield from iter(p.stdout.readline, b"")
            finally:
                p.stdout.close()
                p.wait()
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return status, ctype, body()


# ------------------------------------------------------------------ HTTP

def make_handler(shields: Shields, upstream: Upstream, auth: Auth):
    class H(BaseHTTPRequestHandler):
        server_version = "llm-gateway/1"

        def log_message(self, *a):
            pass

        def _send(self, code, obj, ctype="application/json"):
            data = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if "json" in ctype else ""))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _auth(self):
            hdr = self.headers.get("Authorization") or ""
            if not hdr and self.headers.get("x-api-key"):          # клиенты Anthropic шлют ключ в x-api-key
                hdr = "Bearer " + self.headers["x-api-key"]
            user = auth.check(hdr)
            if user is None:
                self._send(401, {"error": {"message": "неверный или отсутствующий токен прокси", "type": "auth"}})
            return user

        def do_GET(self):
            if self.path in ("/health", "/v1/health"):
                return self._send(200, {"ok": True})
            if urllib.parse.urlsplit(self.path).path.rstrip("/") == "/v1/models":    # Claude Desktop шлёт ?limit=...
                if self._auth() is None:
                    return
                ms = shields.opts.models                 # поля и OpenAI (object), и Anthropic (type, display_name, has_more)
                return self._send(200, {"object": "list", "has_more": False, "first_id": ms[0], "last_id": ms[-1],
                                        "data": [{"id": m, "object": "model", "type": "model", "display_name": m} for m in ms]})
            self._send(404, {"error": {"message": "not allowed", "type": "blocked_path"}})

        def _read_body(self) -> bytes:
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                out = b""
                while True:
                    n = int(self.rfile.readline().strip() or b"0", 16)
                    if n == 0:
                        self.rfile.readline()
                        break
                    if n < 0 or len(out) + n > MAX_BODY:          # размер проверяем до чтения
                        raise Blocked("body_too_large")
                    out += self.rfile.read(n)
                    self.rfile.readline()
                return out
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > MAX_BODY:
                raise Blocked("body_too_large")
            return self.rfile.read(n)

        def do_POST(self):
            t0 = time.time()
            route = urllib.parse.urlsplit(self.path).path.rstrip("/")
            if route not in ("/v1/chat/completions", "/v1/messages", "/v1/messages/count_tokens"):
                return self._send(404, {"error": {"message": "not allowed", "type": "blocked_path"}})
            user = self._auth()
            if user is None:
                return
            if route == "/v1/messages/count_tokens":             # грубая оценка на месте (байты / 4): провайдеру ничего не уходит
                try:
                    return self._send(200, {"input_tokens": len(self._read_body()) // 4})
                except (Blocked, ValueError) as e:
                    return self._send(400, {"type": "error", "error": {"type": "bad_request", "message": type(e).__name__}})
            anth = route == "/v1/messages"
            shield = shields.get(user)
            rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "user": user, "path": route}   # без строки запроса
            try:
                body = json.loads(self._read_body().decode("utf-8"))
                if not isinstance(body, dict):
                    raise Blocked("bad_request")
                rec.update(model=body.get("model") if body.get("model") in shields.opts.models else "other",
                           stream=bool(body.get("stream")), msgs=len(body.get("messages") or []))
                before = dict(shield.counts)
                out = (transform_anthropic if anth else transform_request)(body, shield)
                rec["counts"] = {k: v - before.get(k, 0) for k, v in shield.counts.items() if v != before.get(k, 0)}
                payload = json.dumps(out, ensure_ascii=False).encode("utf-8")
                rec["out_bytes"] = len(payload)
                if shields.opts.dump:                             # аудит: ровно то, что уходит провайдеру
                    with open(shields.opts.dump, "ab") as f:
                        f.write(payload + b"\n")
                mp, mpj = shield.maps(payload.decode("utf-8").replace(MASK_NOTE_J, ""))   # метки-примеры подсказки не в счёт
                if shields.opts.audit:                            # журнал не записан -> не отправляем (fail-closed)
                    shields.opts.audit(dict(rec), payload, dict(mp))
                status, _ctype, lines = upstream.post("/messages" if anth else "/chat/completions", payload)
            except Blocked as b:
                safe = b.detail if all(IDENT.fullmatch(x) or re.fullmatch(r"[А-ЯЁ_: ]{1,40}", x)      # только коды и виды данных
                                       for x in (b.detail or "").split(", ") if x) and len(b.detail or "") <= 80 else "?"
                rec.update(status="blocked", reason=b.reason, detail=safe)
                self._log(rec, t0)
                return self._send(400, {"type": "error", "error": {"type": "pdn_blocked", "code": b.reason, "message":
                    f"Запрос не отправлен: защита ПДн остановила его ({b.reason}{': ' + b.detail if b.detail else ''}). "
                    "Уберите чувствительные данные из текста или обратитесь к администратору."}})
            except Exception as e:                       # сбой фильтра или канала: ничего не отправляем
                rec.update(status="error", reason=type(e).__name__)
                self._log(rec, t0)
                return self._send(502, {"type": "error", "error": {"type": "proxy_error", "message": "Прокси: " + type(e).__name__ + ": " + str(e)[:200]}})
            rec["status"] = status
            rules = shields.opts.secret_args
            try:
                if status == 200 and body.get("stream") and anth:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    rs, ev = AnthropicStreamRestorer(mp, mpj, rules), []

                    def sse(objs):
                        return "".join("event: " + str(o.get("type")) + "\ndata: " + json.dumps(o, ensure_ascii=False) + "\n\n" for o in objs)

                    def flush(ev, last=False):
                        if not ev:
                            return
                        data = "\n".join(x[5:].lstrip() for x in ev if x.startswith("data:"))
                        try:
                            out_ev = sse(rs.event(json.loads(data)))
                        except ValueError:
                            if last:                              # обрезанное последнее событие клиенту не нужно
                                return
                            out_ev = "\n".join(ev) + "\n\n"
                        self.wfile.write(out_ev.encode("utf-8"))
                        self.wfile.flush()
                    for raw in whole_lines(lines, rec):
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line:
                            ev.append(line)
                        else:
                            flush(ev)
                            ev = []
                    flush(ev, last=True)
                    self.wfile.write(sse(rs.flush()).encode("utf-8"))
                    if rs.broken:
                        rec.setdefault("reason", "incomplete_stream")
                    self.close_connection = True
                elif status == 200 and body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    rs, ev = StreamRestorer(mp, mpj, rules), []

                    def put(objs):
                        for o in objs:
                            self.wfile.write(("data: " + json.dumps(o, ensure_ascii=False) + "\n\n").encode("utf-8"))

                    def emit(ev, last=False):                                 # событие SSE: строки до пустой, data может быть в нескольких
                        if not ev:
                            return
                        other = [x for x in ev if not x.startswith("data:")]
                        data = "\n".join(x[5:].lstrip() for x in ev if x.startswith("data:"))
                        if data.strip() == "[DONE]":
                            put(rs.flush(done=True))              # хвост без finish_reason не теряем
                            out_ev = "\n".join(other + ["data: [DONE]"])
                        else:
                            try:
                                out_ev = "\n".join(other + ["data: " + json.dumps(rs.chunk(json.loads(data)), ensure_ascii=False)])
                            except ValueError:
                                if last:                          # обрезанное последнее событие клиенту не нужно
                                    return
                                out_ev = "\n".join(ev)
                        self.wfile.write((out_ev + "\n\n").encode("utf-8"))
                        self.wfile.flush()
                    for raw in whole_lines(lines, rec):
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line:
                            ev.append(line)
                        else:
                            emit(ev)
                            ev = []
                    emit(ev, last=True)
                    put(rs.flush())                               # без [DONE] и finish_reason: обрыв, клиент получит ошибку
                    if rs.broken:
                        rec.setdefault("reason", "incomplete_stream")
                    self.close_connection = True
                else:
                    data = b"".join(lines)
                    if status == 200:
                        data = json.dumps((restore_anthropic if anth else restore_response)(json.loads(data.decode("utf-8")), mp, mpj, rules),
                                          ensure_ascii=False).encode("utf-8")
                    self._send(status, data, "application/json")
            except (BrokenPipeError, ConnectionResetError):
                rec["reason"] = "client_closed"
            except Exception as e:
                rec["reason"] = type(e).__name__
            self._log(rec, t0)

        def _log(self, rec, t0):
            rec["ms"] = int((time.time() - t0) * 1000)
            try:
                LOG_DIR.mkdir(parents=True, exist_ok=True)
                with open(LOG_DIR / "gateway.log", "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                pass
            sys.stderr.write(f"[llm_gateway] {rec.get('model')} {rec.get('status')} {rec.get('reason', '')} {rec['ms']} мс\n")
    return H


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def load_tokens(path: str) -> dict:
    """Файл JSON {"имя пользователя": "токен"}. Токены не короче 20 символов (см. --new-token)."""
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not data:
        raise SystemExit("файл токенов пуст или не словарь {имя: токен}")
    for name, tok in data.items():
        if not isinstance(tok, str) or len(tok) < 20:
            raise SystemExit(f"токен пользователя {name!r} короче 20 символов: создайте через --new-token")
    return data


def build_server(cfg: dict, port: int, level: str, dict_path: str | None, host: str = "127.0.0.1",
                 tokens: dict | None = None, cert: str | None = None, key: str | None = None,
                 ner: str = "off", safe_words=(), dump_sent: str | None = None, audit=None):
    if host not in LOOPBACK:                                   # доступ по сети: только с личными токенами и шифрованием
        if not tokens:
            raise SystemExit("для доступа по сети нужны личные токены пользователей (--tokens файл.json)")
        if not cert:
            raise SystemExit("для доступа по сети нужен TLS (--cert и --key): до фильтра запрос идёт с настоящими данными")
    models = tuple(m.strip() for m in cfg.get("LLM_GATEWAY_MODELS", "").split(",") if m.strip())
    mode = cfg.get("LLM_GATEWAY_SYSTEM") or "keep"
    if mode not in ("keep", "to_user"):
        raise SystemExit(f"LLM_GATEWAY_SYSTEM: keep или to_user, а не {mode!r}")
    secrets_mode = cfg.get("LLM_GATEWAY_SECRETS") or "block"
    if secrets_mode not in ("block", "mask"):
        raise SystemExit(f"LLM_GATEWAY_SECRETS: block или mask, а не {secrets_mode!r}")
    rules = [SecretArg(r) for r in (cfg.get("LLM_GATEWAY_SECRET_ARGS") or "").split(";") if r.strip()]
    if not cfg.get("LLM_GATEWAY_UPSTREAM") or not models:
        raise SystemExit("нужны LLM_GATEWAY_UPSTREAM (адрес API провайдера с /v1) и LLM_GATEWAY_MODELS (модели через запятую)")
    up_url = urllib.parse.urlsplit(cfg["LLM_GATEWAY_UPSTREAM"])
    if up_url.scheme != "https" and not (up_url.scheme == "http" and up_url.hostname in LOOPBACK):
        raise SystemExit("LLM_GATEWAY_UPSTREAM: только https (ключ провайдера идёт в заголовке); http допустим лишь для 127.0.0.1")
    d = dp.Dictionary.from_json(dict_path) if dict_path else None
    shields = Shields(d, level, ner, safe_words, Opts(models, mode, secrets_mode, dump_sent, audit, rules))
    transport = cfg.get("LLM_GATEWAY_TRANSPORT") or "urllib"           # закреплён: без разрешения auto канал сам не меняется
    if transport not in ("urllib", "curl", "auto"):
        raise SystemExit(f"LLM_GATEWAY_TRANSPORT: urllib, curl или auto, а не {transport!r}")
    up = Upstream(cfg["LLM_GATEWAY_UPSTREAM"], cfg.get("LLM_GATEWAY_API_KEY", ""), transport)
    srv = ThreadingHTTPServer((host, port), make_handler(shields, up, Auth(tokens, cfg.get("LLM_GATEWAY_TOKEN", ""))))
    srv.daemon_threads = True
    if cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)   # рукопожатие в потоке клиента
    return srv, shields


def main(argv=None, audit=None) -> int:
    """audit: функция audit(rec, payload, mp) для своего журнала (обёртка компании), см. Opts."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--env-file", help="файл КЛЮЧ=значение с LLM_GATEWAY_* (переменные окружения главнее)")
    ap.add_argument("--port", type=int)
    ap.add_argument("--level", default="standard", choices=dp.LEVELS)
    ap.add_argument("--dict", dest="dict_path")
    ap.add_argument("--dump-sent", dest="dump_sent", help="файл: копия каждого запроса, ушедшего провайдеру (после обезличивания), для аудита")
    ap.add_argument("--host", default="127.0.0.1", help="адрес прослушивания; не 127.0.0.1 = доступ по сети (нужны --tokens и TLS)")
    ap.add_argument("--tokens", help="JSON {\"имя\": \"токен\"}: личные токены пользователей (у каждого своя карта замен)")
    ap.add_argument("--cert", help="сертификат TLS (PEM)")
    ap.add_argument("--key", help="закрытый ключ TLS (PEM)")
    ap.add_argument("--new-token", metavar="ИМЯ", help="напечатать новый случайный токен для пользователя и выйти")
    ap.add_argument("--ner", default="off", choices=["off", "auto", "require"],
                    help="распознавание имён библиотекой natasha: по умолчанию off (auto может блокировать документы из-за остатков; лучше словарь)")
    ap.add_argument("--safe-words", help="файл: слова, которые нельзя маскировать как имена (товары, должности), по слову в строке")
    a = ap.parse_args(argv)
    if a.new_token:
        print(json.dumps({a.new_token: secrets.token_urlsafe(24)}, ensure_ascii=False))
        return 0
    cfg = load_cfg(a.env_file)
    if not cfg.get("LLM_GATEWAY_API_KEY"):
        print("нет LLM_GATEWAY_API_KEY (переменная окружения или --env-file)", file=sys.stderr)
        return 2
    port = a.port or int(cfg.get("LLM_GATEWAY_PORT") or 8787)
    tokens = load_tokens(a.tokens) if a.tokens else None
    safe = [l.strip() for l in Path(a.safe_words).read_text(encoding="utf-8-sig").splitlines() if l.strip() and not l.startswith("#")] if a.safe_words else []
    srv, shields = build_server(cfg, port, a.level, a.dict_path or cfg.get("LLM_GATEWAY_DICT"), a.host, tokens, a.cert, a.key,
                                a.ner, safe, a.dump_sent, audit)
    o = shields.opts
    scheme = "https" if a.cert else "http"
    print(f"llm_gateway: {scheme}://{a.host}:{port}/v1  уровень={a.level} system={o.system} секреты={o.secrets} пользователей={len(tokens or {}) or 'локальный режим'} "
          f"модели={', '.join(o.models)}", file=sys.stderr)
    if not (a.dict_path or cfg.get("LLM_GATEWAY_DICT")):
        print("ВНИМАНИЕ: словарь имён и компаний не задан (--dict): отдельные имена и названия фильтр ловит только эвристикой.", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
