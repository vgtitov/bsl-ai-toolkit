"""HTTP-сервис: свойства при `object add`, шаблоны URL и методы (`1c-meta http`).

Каркас сервиса — эталон EDT (`templates/objects`). Шаблон URL и метод пишутся по формату корпуса типовой
ERP 2.5 (EDT: `urlTemplates`/`methods`, `httpMethod` для GET не пишется) и выгрузки Конфигуратора
(`URLTemplate`/`Method` в `ChildObjects`, `HTTPMethod` всегда; загрузка и обратная выгрузка в 8.3.27
совпали байт в байт). Обработчик по умолчанию — `<Шаблон><Метод>`, как предлагает Конфигуратор; функцию
в модуле сервиса движок не пишет, а предупреждает, если её нет.
"""
from __future__ import annotations

import re
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from onec_metadata.ops import OpPreconditionError
from onec_metadata.validate import validate_name

REUSE = ("DontUse", "Use", "AutoUse")
# GET/POST/PUT — в корпусе ERP и выгрузках; остальные — значения перечисления HTTPМетод [проверить]
HTTP_METHODS = ("Any", "GET", "POST", "PUT", "DELETE", "PATCH", "MERGE", "OPTIONS", "HEAD", "CONNECT",
                "TRACE", "COPY", "LOCK", "MKCOL", "MOVE", "PROPFIND", "PROPPATCH", "UNLOCK")
_HTTP = {m.lower(): m for m in HTTP_METHODS}


@dataclass
class HttpService:
    root_url: str = ""
    reuse_sessions: str | None = None
    session_max_age: int | None = None


def prepare(svc: HttpService) -> HttpService:
    if not re.fullmatch(r"[A-Za-z0-9_.\-~]+", svc.root_url or ""):
        raise OpPreconditionError(f"--root-url '{svc.root_url}': корневой URL без '/' (латиница, цифры, _ . - ~), "
                                  "напр. wms")
    if svc.reuse_sessions is not None and svc.reuse_sessions not in REUSE:
        raise OpPreconditionError(f"--reuse-sessions {svc.reuse_sessions}: допустимо {'|'.join(REUSE)}")
    if svc.session_max_age is not None and svc.session_max_age < 0:
        raise OpPreconditionError("--session-max-age: целое не меньше нуля")
    return svc


def fill(text: str, fmt: str, svc: HttpService, set_edt_prop) -> str:
    """`set_edt_prop(text, tag, value, default)` — помощник object.py (место по порядку эталона)."""
    vals = {"rootURL": svc.root_url, "reuseSessions": svc.reuse_sessions,
            "sessionMaxAge": None if svc.session_max_age is None else str(svc.session_max_age)}
    for tag, value in vals.items():
        if value is None:
            continue
        if fmt == "edt":
            # в корпусе все три свойства записаны всегда — пишем явно, а не по умолчанию EDT
            text = set_edt_prop(text, tag, escape(value), None)
        else:
            cap = tag[0].upper() + tag[1:]
            text, n = re.subn(rf"<{cap}/>|<{cap}>[^<]*</{cap}>", lambda _: f"<{cap}>{escape(value)}</{cap}>",
                              text, count=1)
            if not n:
                raise OpPreconditionError(f"эталон: нет свойства {cap}")
    return text


# ---------- файл сервиса ----------

def _paths(root: Path, fmt: str, service: str) -> tuple[Path, Path]:
    d = root / "HTTPServices"
    if fmt == "edt":
        return d / service / f"{service}.mdo", d / service / "Module.bsl"
    return d / f"{service}.xml", d / service / "Ext" / "Module.bsl"


def _read(path: Path) -> tuple[str, bool, str]:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    if "<objectBelonging>Adopted" in text or "<ObjectBelonging>Adopted" in text:
        raise OpPreconditionError("HTTP-сервис заимствованный — шаблоны и методы добавляют в основной конфигурации")
    return text.replace("\r\n", "\n"), raw.startswith(b"\xef\xbb\xbf"), "\r\n" if "\r\n" in text else "\n"


def _write(path: Path, text: str, bom: bool, nl: str) -> None:
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.replace("\n", nl).encode("utf-8"))


def _check_langs(synonyms: dict[str, str]) -> None:
    for k in synonyms:
        if not re.fullmatch(r"[A-Za-z]{2,3}(?:_[A-Za-z]{2})?", k):
            raise OpPreconditionError(f"--synonym: код языка '{k}' — ru, en, kk…")


def _syn_edt(synonyms: dict[str, str], ind: str) -> str:
    return "".join(f"{ind}<synonym>\n{ind}  <key>{k}</key>\n{ind}  <value>{escape(v)}</value>\n{ind}</synonym>\n"
                   for k, v in synonyms.items())


def _syn_cfg(synonyms: dict[str, str], ind: str) -> str:
    if not synonyms:
        return f"{ind}<Synonym/>\n"
    items = "".join(f"{ind}\t<v8:item>\n{ind}\t\t<v8:lang>{k}</v8:lang>\n{ind}\t\t<v8:content>{escape(v)}"
                    f"</v8:content>\n{ind}\t</v8:item>\n" for k, v in synonyms.items())
    return f"{ind}<Synonym>\n{items}{ind}</Synonym>\n"


def _edt_templates(text: str) -> list[re.Match]:
    return list(re.finditer(r"^  <urlTemplates uuid=\"[^\"]+\">\n    <name>([^<]+)</name>\n.*?^  </urlTemplates>\n",
                            text, re.M | re.S))


def _cfg_templates(text: str) -> list[re.Match]:
    return list(re.finditer(r"^\t\t\t<URLTemplate uuid=\"[^\"]+\">\n\t\t\t\t<Properties>\n\t\t\t\t\t<Name>([^<]+)"
                            r"</Name>\n.*?^\t\t\t</URLTemplate>\n", text, re.M | re.S))


def _service(root: Path, fmt: str, service: str) -> Path:
    validate_name(service)
    path = _paths(root, fmt, service)[0]
    if not path.is_file():
        raise OpPreconditionError(f"HTTP-сервиса {service} нет: {path} (создай: object add --kind HTTPService)")
    return path


def add_template(root: Path, fmt: str, service: str, name: str, template: str,
                 synonyms: dict[str, str] | None = None) -> None:
    validate_name(name)
    if not template.startswith("/") or any(c in template for c in "<>&\"' \t\n"):
        raise OpPreconditionError(f"--template '{template}': путь от корня сервиса, начинается с '/', "
                                  "параметры в фигурных скобках: /orders/{{Номер}}")
    path = _service(root, fmt, service)
    text, bom, nl = _read(path)
    synonyms = synonyms or {}
    _check_langs(synonyms)
    found = _edt_templates(text) if fmt == "edt" else _cfg_templates(text)
    if any(m.group(1) == name for m in found):
        raise OpPreconditionError(f"шаблон {name} в сервисе {service} уже есть")
    u = uuid.uuid4()
    if fmt == "edt":
        block = (f'  <urlTemplates uuid="{u}">\n    <name>{name}</name>\n{_syn_edt(synonyms, "    ")}'
                 f"    <template>{escape(template)}</template>\n  </urlTemplates>\n")
        end = "</mdclass:HTTPService>"
        if text.count(end) != 1:
            raise OpPreconditionError(f"{path}: не найден конец описания сервиса")
        text = text.replace(end, block + end)
    else:
        block = (f'\t\t\t<URLTemplate uuid="{u}">\n\t\t\t\t<Properties>\n\t\t\t\t\t<Name>{name}</Name>\n'
                 f"{_syn_cfg(synonyms, chr(9) * 5)}\t\t\t\t\t<Comment/>\n"
                 f"\t\t\t\t\t<Template>{escape(template)}</Template>\n\t\t\t\t</Properties>\n"
                 "\t\t\t\t<ChildObjects/>\n\t\t\t</URLTemplate>\n")
        text = _into_children(text, "\t\t", "\t</HTTPService>\n", block, path)
    _write(path, text, bom, nl)


def _into_children(text: str, ind: str, owner_end: str, block: str, path: Path, start: int = 0) -> str:
    """Блок — последним в `<ChildObjects>` с отступом `ind`, найденный после `start` (пустой — раскрыть)."""
    end = text.index(owner_end, start)
    empty = f"\n{ind}<ChildObjects/>\n"              # с переводом строки: иначе совпадёт хвост вложенного
    close = f"\n{ind}</ChildObjects>\n"
    i = text.rfind(empty, start, end)
    if i >= 0:
        return text[:i + 1] + f"{ind}<ChildObjects>\n{block}{close[1:]}" + text[i + len(empty):]
    i = text.rfind(close, start, end)
    if i < 0:
        raise OpPreconditionError(f"{path}: не найден блок ChildObjects")
    return text[:i + 1] + block + text[i + 1:]


def add_method(root: Path, fmt: str, service: str, template: str, name: str, http_method: str = "GET",
               handler: str | None = None, synonyms: dict[str, str] | None = None) -> str:
    """Метод шаблона URL. Возвращает имя обработчика."""
    validate_name(name)
    m = _HTTP.get((http_method or "").lower())
    if not m:
        raise OpPreconditionError(f"--http {http_method}: допустимо {'|'.join(HTTP_METHODS)}")
    handler = handler or f"{template}{name}"
    validate_name(handler)
    path = _service(root, fmt, service)
    text, bom, nl = _read(path)
    synonyms = synonyms or {}
    _check_langs(synonyms)
    found = {x.group(1): x for x in (_edt_templates(text) if fmt == "edt" else _cfg_templates(text))}
    if template not in found:
        raise OpPreconditionError(f"шаблона {template} в сервисе {service} нет; есть: {', '.join(found) or '—'}")
    t = found[template]
    names = re.findall(r"^      <name>([^<]+)</name>" if fmt == "edt" else r"^\t\t\t\t\t\t\t<Name>([^<]+)</Name>",
                       t.group(0), re.M)
    if name in names:
        raise OpPreconditionError(f"метод {name} у шаблона {template} уже есть")
    u = uuid.uuid4()
    if fmt == "edt":
        http = "" if m == "GET" else f"      <httpMethod>{m}</httpMethod>\n"     # GET EDT не пишет (корпус)
        block = (f'    <methods uuid="{u}">\n      <name>{name}</name>\n{_syn_edt(synonyms, "      ")}'
                 f"{http}      <handler>{handler}</handler>\n    </methods>\n")
        pos = t.end() - len("  </urlTemplates>\n")
        text = text[:pos] + block + text[pos:]
    else:
        block = (f'\t\t\t\t\t<Method uuid="{u}">\n\t\t\t\t\t\t<Properties>\n\t\t\t\t\t\t\t<Name>{name}</Name>\n'
                 f"{_syn_cfg(synonyms, chr(9) * 7)}\t\t\t\t\t\t\t<Comment/>\n"
                 f"\t\t\t\t\t\t\t<HTTPMethod>{m}</HTTPMethod>\n\t\t\t\t\t\t\t<Handler>{handler}</Handler>\n"
                 "\t\t\t\t\t\t</Properties>\n\t\t\t\t\t</Method>\n")
        text = _into_children(text, "\t\t\t\t", "\t\t\t</URLTemplate>\n", block, path, t.start())
    _write(path, text, bom, nl)
    bsl = _paths(root, fmt, service)[1]
    code = bsl.read_bytes().decode("utf-8-sig", errors="replace") if bsl.is_file() else ""
    if not re.search(rf"(?im)^\s*(?:Функция|Function)\s+{re.escape(handler)}\s*\(", code):
        print(f"[!] в модуле сервиса нет функции {handler}(Запрос) — напиши её (возвращает HTTPСервисОтвет), "
              f"иначе вызов метода вернёт ошибку: {bsl}", file=sys.stderr)
    return handler
