# /// script
# dependencies = []
# ///
"""CLI для Jira и Confluence (Server/DC и Cloud) — чтение задач и базы знаний, публикация страниц.

Задумка: Claude Code (и человек) достаёт контекст задачи из Jira и знания из Confluence
одной командой, без MCP и внешних библиотек. Только stdlib, кроссплатформенно.

Примеры:
  python scripts/atlassian.py jira issue PROJ-123 --comments
  python scripts/atlassian.py jira search "project = PROJ AND status = Done" --limit 10
  python scripts/atlassian.py conf page 123456789             # id, URL или точный заголовок
  python scripts/atlassian.py conf tree 123456700 --depth 2   # дерево раздела
  python scripts/atlassian.py conf search "критерии приёмки"
  python scripts/atlassian.py conf publish docs/page.md --parent 123456701
                                    # строка из ![подпись](снимок.png) — картинка; файл грузится вложением

Окружение (.env в CWD/корне репо подхватывается, уже установленное не перетирается):
  JIRA_URL / CONFLUENCE_URL          — базовые URL (https://jira.example.com)
  JIRA_PAT / CONFLUENCE_PAT          — персональный токен → Bearer (Server/DC)
  JIRA_USER / CONFLUENCE_USER        — если задан, аутентификация Basic user:token (Cloud)
Публикация (conf publish) требует токен с правом записи; чтение работает и с read-only.
"""
import argparse
import base64
import html as _html
import json
import os
import re
import stat
import sys
import urllib.parse
import urllib.request
from pathlib import Path

# Windows-консоль по умолчанию cp1251 — печать '→'/'—'/кириллицы роняет скрипт. Принудительно UTF-8.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp"))
try:
    import onec_ops_mcp as _ops
    _ops.load_dotenv_defaults()
except Exception:  # автономный запуск без mcp/ — мини-разбор .env
    for _d in (os.getcwd(), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))):
        _p = os.path.join(_d, ".env")
        if os.path.isfile(_p):
            for _ln in open(_p, encoding="utf-8", errors="replace").read().splitlines():
                _ln = _ln.strip()
                if _ln and not _ln.startswith("#") and "=" in _ln:
                    _k, _v = _ln.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip().strip("'\""))


# ---------- общее ----------

def _base(kind: str) -> str:
    url = os.environ.get(f"{kind}_URL", "")
    if not url:
        raise SystemExit(f"Не задан {kind}_URL (в окружении или .env)")
    return url.rstrip("/")


def _headers(kind: str) -> dict:
    user = os.environ.get(f"{kind}_USER", "")
    tok = os.environ.get(f"{kind}_PAT", "") or os.environ.get(f"{kind}_TOKEN", "")
    if not tok:
        raise SystemExit(f"Не задан {kind}_PAT (токен; в окружении или .env)")
    if user:  # Cloud: Basic email:api_token
        cred = base64.b64encode(f"{user}:{tok}".encode()).decode()
        return {"Authorization": f"Basic {cred}", "Accept": "application/json"}
    return {"Authorization": f"Bearer {tok}", "Accept": "application/json"}


def _req(kind: str, path: str, payload=None, method: str | None = None):
    url = _base(kind) + path
    data = json.dumps(payload).encode() if payload is not None else None
    hdrs = _headers(kind)
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"), headers=hdrs)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")


def html_to_text(s: str) -> str:
    """view/storage-HTML → плоский текст (грубо, для чтения агентом)."""
    s = re.sub(r"<(script|style)\b.*?</\1>", " ", s or "", flags=re.S | re.I)
    s = re.sub(r"</(p|div|li|tr|h[1-6]|table)>", "\n", s, flags=re.I)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</t[dh]>", " | ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = _html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


# ---------- Jira ----------

_JIRA_FIELDS = "summary,status,issuetype,priority,assignee,reporter,created,updated,description,labels,components,timetracking,parent"


def _fmt_issue(d: dict, comments: bool) -> str:
    f = d.get("fields") or {}
    def nm(x, k="displayName"):
        return (x or {}).get(k) or (x or {}).get("name") or ""
    out = [f"{d.get('key')}  {f.get('summary', '')}",
           f"тип: {nm(f.get('issuetype'), 'name')} | статус: {nm(f.get('status'), 'name')} | "
           f"приоритет: {nm(f.get('priority'), 'name')}",
           f"исполнитель: {nm(f.get('assignee'))} | автор: {nm(f.get('reporter'))}",
           f"создана: {str(f.get('created', ''))[:10]} | обновлена: {str(f.get('updated', ''))[:10]}"]
    tt = f.get("timetracking") or {}
    if tt.get("originalEstimate") or tt.get("timeSpent"):
        out.append(f"оценка: {tt.get('originalEstimate', '—')} | затрачено: {tt.get('timeSpent', '—')}")
    if f.get("labels"):
        out.append("метки: " + ", ".join(f["labels"]))
    desc = f.get("description")
    if isinstance(desc, str) and desc.strip():
        out += ["", desc.strip()]
    if comments:
        for c in ((f.get("comment") or {}).get("comments") or []):
            out += ["", f"— {nm(c.get('author'))} {str(c.get('created', ''))[:16]}:",
                    str(c.get("body", "")).strip()]
    return "\n".join(out)


def jira_issue(key: str, comments: bool, as_json: bool) -> int:
    fields = _JIRA_FIELDS + (",comment" if comments else "")
    d = _req("JIRA", f"/rest/api/2/issue/{key}?fields={fields}")
    print(json.dumps(d, ensure_ascii=False, indent=1) if as_json else _fmt_issue(d, comments))
    return 0


def jira_search(jql: str, limit: int, as_json: bool) -> int:
    q = urllib.parse.urlencode({"jql": jql, "maxResults": limit,
                                "fields": "summary,status,issuetype,assignee,updated"})
    d = _req("JIRA", f"/rest/api/2/search?{q}")
    if as_json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return 0
    total = d.get("total", 0)
    for it in d.get("issues") or []:
        f = it.get("fields") or {}
        print(f"{it.get('key'):<12} {(f.get('status') or {}).get('name', ''):<16} "
              f"{str(f.get('updated', ''))[:10]}  {f.get('summary', '')}")
    print(f"-- всего: {total} (показано {min(limit, total)})")
    return 0


# ---------- Confluence ----------

def conf_page_id(ref: str) -> str:
    """id страницы по id / URL (/pages/<id>) / точному заголовку."""
    if re.fullmatch(r"\d+", ref):
        return ref
    m = re.search(r"pageId=(\d+)", ref) or re.search(r"/pages/(\d+)", ref)
    if m:
        return m.group(1)
    q = urllib.parse.urlencode({"cql": f'title = "{ref}"', "limit": "1"})
    res = _req("CONFLUENCE", f"/rest/api/content/search?{q}").get("results") or []
    if not res:
        raise SystemExit(f"Страница не найдена: {ref}")
    return res[0]["id"]


def conf_page(ref: str, storage: bool, as_json: bool) -> int:
    pid = conf_page_id(ref)
    d = _req("CONFLUENCE", f"/rest/api/content/{pid}?expand=body.storage,version,space,ancestors")
    body = ((d.get("body") or {}).get("storage") or {}).get("value", "")
    if as_json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return 0
    path = " / ".join(a.get("title", "") for a in d.get("ancestors") or [])
    print(f"{d.get('title')}  (id={pid}, space={(d.get('space') or {}).get('key')}, "
          f"v{(d.get('version') or {}).get('number')})")
    if path:
        print(f"путь: {path}")
    print()
    print(body if storage else html_to_text(body))
    return 0


def conf_tree(ref: str, depth: int) -> int:
    def walk(pid: str, level: int):
        res = _req("CONFLUENCE", f"/rest/api/content/{pid}/child/page?limit=200").get("results") or []
        for ch in res:
            print("  " * level + f"- {ch.get('title')} (id={ch.get('id')})")
            if level + 1 < depth:
                walk(ch["id"], level + 1)
    pid = conf_page_id(ref)
    d = _req("CONFLUENCE", f"/rest/api/content/{pid}")
    print(f"{d.get('title')} (id={pid})")
    walk(pid, 0)
    return 0


def conf_search(query: str, limit: int) -> int:
    cql = query[4:] if query.startswith("cql:") else f'type = page and text ~ "{query}"'
    q = urllib.parse.urlencode({"cql": cql, "limit": limit})
    res = _req("CONFLUENCE", f"/rest/api/content/search?{q}").get("results") or []
    for r in res:
        print(f"{r.get('id'):<12} {r.get('title')}")
    if not res:
        print("-- ничего не найдено")
    return 0


# --- markdown → storage (публикация одностраничников) ---

def _fmt_text(s: str) -> str:
    s = _html.escape(s, quote=False)
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)


def _inline(s: str) -> str:
    parts = re.split(r"`([^`]*)`", s)
    out = []
    for idx, part in enumerate(parts):
        if idx % 2:
            out.append(f"<code>{_html.escape(part, quote=False)}</code>")
            continue
        pos, segs = 0, []
        for m in re.finditer(r"\[([^\]]+)\]\(([^)]+)\)", part):
            segs.append(_fmt_text(part[pos:m.start()]))
            href = urllib.parse.quote(m.group(2), safe="/:?#@!$&'()*+,;=%._~-")
            segs.append(f'<a href="{_html.escape(href, quote=True)}">{_fmt_text(m.group(1))}</a>')
            pos = m.end()
        segs.append(_fmt_text(part[pos:]))
        out.append("".join(segs))
    return "".join(out)


_IMG = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_IMG_LINE = re.compile(r"(?:\s*!\[[^\]]*\]\([^)\s]+\))+\s*")
IMG_WIDTH = 320  # телефонный снимок в полный рост — читаемо и не на весь экран
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 64 * 1024 * 1024
_IMAGE_SIGNATURES = {
    ".png": lambda header: header.startswith(b"\x89PNG\r\n\x1a\n"),
    ".jpg": lambda header: header.startswith(b"\xff\xd8\xff"),
    ".jpeg": lambda header: header.startswith(b"\xff\xd8\xff"),
    ".gif": lambda header: header.startswith((b"GIF87a", b"GIF89a")),
    ".webp": lambda header: len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP",
}


def _is_url(src: str) -> bool:
    return bool(re.match(r"https?://", src))


def _windows_relative_image_path(src: str) -> Path:
    import ntpath

    if not isinstance(src, str) or not src or src.startswith(("/", "\\")):
        raise SystemExit("недопустимый путь картинки")
    if ntpath.isabs(src) or ntpath.splitdrive(src)[0] or ":" in src:
        raise SystemExit("недопустимый путь картинки")
    parts = src.replace("/", "\\").split("\\")
    if any(not part or part in (".", "..") for part in parts):
        raise SystemExit("недопустимый путь картинки")
    return Path(*parts)


def _windows_normalized_handle_path(path: str) -> str:
    import ntpath

    if path.startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[8:]
    elif path.startswith("\\\\?\\"):
        path = path[4:]
    normalized = ntpath.normpath(path)
    if len(normalized) == 3 and normalized[1:] == ":\\":
        return normalized
    return normalized.rstrip("\\")


def _windows_path_is_under(root: str, candidate: str) -> bool:
    import ntpath

    try:
        root_path = _windows_normalized_handle_path(root)
        candidate_path = _windows_normalized_handle_path(candidate)
        root_drive, root_tail = ntpath.splitdrive(root_path)
        candidate_drive, candidate_tail = ntpath.splitdrive(candidate_path)
        if root_drive != candidate_drive:
            return False
        if root_tail == "\\":
            return candidate_tail.startswith("\\")
        prefix = root_tail.rstrip("\\") + "\\"
        return candidate_tail == root_tail or candidate_tail.startswith(prefix)
    except ValueError:
        return False


def _open_local_image_windows(document_dir: Path, relative: Path, src: str) -> tuple[int, str]:
    relative = _windows_relative_image_path(src)
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
    except (ImportError, AttributeError) as error:
        raise SystemExit("безопасное открытие локальной картинки недоступно на этой платформе") from error

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except AttributeError as error:
        raise SystemExit("безопасное открытие локальной картинки недоступно на этой платформе") from error

    class _FileInfo(ctypes.Structure):
        _fields_ = [
            ("file_attributes", wintypes.DWORD),
            ("creation_time_low", wintypes.DWORD), ("creation_time_high", wintypes.DWORD),
            ("last_access_low", wintypes.DWORD), ("last_access_high", wintypes.DWORD),
            ("last_write_low", wintypes.DWORD), ("last_write_high", wintypes.DWORD),
            ("volume_serial", wintypes.DWORD),
            ("file_size_high", wintypes.DWORD), ("file_size_low", wintypes.DWORD),
            ("number_of_links", wintypes.DWORD),
            ("file_index_high", wintypes.DWORD), ("file_index_low", wintypes.DWORD),
        ]

    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetFileType.argtypes = [ctypes.c_void_p]
    kernel32.GetFileType.restype = wintypes.DWORD
    kernel32.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.POINTER(_FileInfo)]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.GetFinalPathNameByHandleW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR,
                                                   wintypes.DWORD, wintypes.DWORD]
    kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD

    GENERIC_READ = 0x80000000
    FILE_SHARE_READ_WRITE = 0x00000003
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x00000080
    FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    FILE_TYPE_DISK = 0x0001

    def create(path: Path, flags: int):
        handle = kernel32.CreateFileW(str(path), GENERIC_READ, FILE_SHARE_READ_WRITE, None,
                                      OPEN_EXISTING, flags, None)
        if not handle or handle == ctypes.c_void_p(-1).value:
            raise SystemExit(f"нет файла картинки: {src}")
        return handle

    def close(handle) -> None:
        if handle:
            kernel32.CloseHandle(handle)

    def info(handle) -> tuple[int, tuple[int, int, int]]:
        if kernel32.GetFileType(handle) != FILE_TYPE_DISK:
            raise SystemExit(f"нет файла картинки: {src}")
        details = _FileInfo()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(details)):
            raise SystemExit("безопасное открытие локальной картинки недоступно на этой платформе")
        return details.file_attributes, (details.volume_serial, details.file_index_high, details.file_index_low)

    def final_path(handle) -> str:
        buffer = ctypes.create_unicode_buffer(32768)
        length = kernel32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        if not length or length >= len(buffer):
            raise SystemExit("безопасное открытие локальной картинки недоступно на этой платформе")
        return buffer.value

    root_handle = create(document_dir, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
    try:
        root_attributes, root_identity = info(root_handle)
        if not root_attributes & FILE_ATTRIBUTE_DIRECTORY or root_attributes & FILE_ATTRIBUTE_REPARSE_POINT:
            raise SystemExit("каталог документа недоступен")
        root_path = final_path(root_handle)
        root_attributes_again, root_identity_again = info(root_handle)
        if (root_attributes_again != root_attributes or root_identity_again != root_identity
                or _windows_normalized_handle_path(final_path(root_handle))
                != _windows_normalized_handle_path(root_path)):
            raise SystemExit("каталог документа недоступен")
        current = document_dir
        for part in relative.parts:
            current /= part
            try:
                details = os.lstat(current)
            except OSError as error:
                raise SystemExit(f"нет файла картинки: {src}") from error
            if stat.S_ISLNK(details.st_mode) or getattr(details, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                raise SystemExit(f"символическая ссылка в пути картинки: {src}")

        handle = create(document_dir / relative, FILE_FLAG_OPEN_REPARSE_POINT | FILE_ATTRIBUTE_NORMAL)
        try:
            attributes, _ = info(handle)
            if attributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT):
                raise SystemExit(f"нет файла картинки: {src}")
            resolved = final_path(handle)
            root_attributes_after, root_identity_after = info(root_handle)
            root_path_after = final_path(root_handle)
            if (root_attributes_after != root_attributes or root_identity_after != root_identity
                    or _windows_normalized_handle_path(root_path_after)
                    != _windows_normalized_handle_path(root_path)
                    or not _windows_path_is_under(root_path_after, resolved)):
                raise SystemExit(f"картинка вне каталога документа: {src}")
            try:
                fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0))
            except OSError as error:
                raise SystemExit("безопасное открытие локальной картинки недоступно на этой платформе") from error
            handle = None
            return fd, resolved
        finally:
            close(handle)
    finally:
        close(root_handle)


def _open_local_image(document_dir: Path, candidate: Path, relative: Path, src: str) -> int:
    if os.name == "nt":
        fd, _ = _open_local_image_windows(document_dir, relative, src)
        return fd
    if os.name != "posix":
        raise SystemExit("безопасное открытие локальной картинки недоступно на этой платформе")
    directory_flag = getattr(os, "O_DIRECTORY", None)
    nofollow_flag = getattr(os, "O_NOFOLLOW", None)
    nonblock_flag = getattr(os, "O_NONBLOCK", None)
    if (directory_flag is None or nofollow_flag is None or nonblock_flag is None
            or os.open not in getattr(os, "supports_dir_fd", ())):
        raise SystemExit("безопасное открытие локальной картинки недоступно на этой платформе")
    if not stat.S_ISREG(os.lstat(candidate).st_mode):
        raise SystemExit(f"нет файла картинки: {src}")
    root_fd = None
    current_fd = None
    try:
        root_fd = os.open(document_dir, os.O_RDONLY | directory_flag | nofollow_flag)
        current_fd = root_fd
        for part in relative.parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | directory_flag | nofollow_flag, dir_fd=current_fd)
            if current_fd != root_fd:
                os.close(current_fd)
            current_fd = next_fd
        fd = os.open(relative.parts[-1], os.O_RDONLY | nonblock_flag | nofollow_flag, dir_fd=current_fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise SystemExit(f"нет файла картинки: {src}")
        return fd
    except OSError as error:
        raise SystemExit(f"нет файла картинки: {src}") from error
    finally:
        if current_fd is not None and current_fd != root_fd:
            os.close(current_fd)
        if root_fd is not None:
            os.close(root_fd)


def _local_image_snapshot(document_dir: Path, src: str, remaining_bytes: int) -> tuple[str, bytes, str]:
    if remaining_bytes <= 0:
        raise SystemExit("общий размер картинок превышает лимит")
    if os.name == "nt":
        relative = _windows_relative_image_path(src)
        check = _IMAGE_SIGNATURES.get(relative.suffix.lower())
        if check is None:
            raise SystemExit(f"неподдерживаемый тип изображения: {src}")
        read_limit = min(MAX_IMAGE_BYTES, remaining_bytes)
        fd = None
        try:
            fd, image_path = _open_local_image_windows(document_dir, relative, src)
            with os.fdopen(fd, "rb") as stream:
                fd = None
                data = stream.read(read_limit + 1)
        except OSError as error:
            raise SystemExit(f"нет файла картинки: {src}") from error
        finally:
            if fd is not None:
                os.close(fd)
        if len(data) > read_limit:
            if remaining_bytes <= MAX_IMAGE_BYTES:
                raise SystemExit("общий размер картинок превышает лимит")
            raise SystemExit(f"размер картинки превышает лимит: {src}")
        if not check(data[:12]):
            raise SystemExit(f"неверный тип изображения: {src}")
        return os.path.basename(src), data, image_path
    candidate = document_dir / src
    try:
        relative = candidate.relative_to(document_dir)
    except ValueError:
        relative = None
    if relative is not None:
        current = document_dir
        for part in relative.parts:
            current /= part
            if current.is_symlink():
                raise SystemExit(f"символическая ссылка в пути картинки: {src}")
    try:
        image = candidate.resolve(strict=True)
    except OSError as error:
        raise SystemExit(f"нет файла картинки: {src}") from error
    try:
        image.relative_to(document_dir)
    except ValueError as error:
        raise SystemExit(f"картинка вне каталога документа: {src}") from error
    check = _IMAGE_SIGNATURES.get(image.suffix.lower())
    if check is None:
        raise SystemExit(f"неподдерживаемый тип изображения: {src}")
    if relative is None or any(part in (".", "..") for part in relative.parts):
        raise SystemExit(f"картинка вне каталога документа: {src}")
    read_limit = min(MAX_IMAGE_BYTES, remaining_bytes)
    fd = None
    try:
        fd = _open_local_image(document_dir, candidate, relative, src)
        with os.fdopen(fd, "rb") as stream:
            fd = None
            data = stream.read(read_limit + 1)
    except OSError as error:
        raise SystemExit(f"нет файла картинки: {src}") from error
    finally:
        if fd is not None:
            os.close(fd)
    if len(data) > read_limit:
        if remaining_bytes <= MAX_IMAGE_BYTES:
            raise SystemExit("общий размер картинок превышает лимит")
        raise SystemExit(f"размер картинки превышает лимит: {src}")
    if not check(data[:12]):
        raise SystemExit(f"неверный тип изображения: {src}")
    return os.path.basename(src), data, str(image)


def md_images(md: str) -> list[str]:
    """Локальные картинки страницы (пути как в md): строки, состоящие только из ![подпись](файл)."""
    out = []
    for ln in md.splitlines():
        if _IMG_LINE.fullmatch(ln):
            out += [src for _, src in _IMG.findall(ln) if not _is_url(src) and src not in out]
    return out


def _image(alt: str, src: str) -> str:
    ref = (f'<ri:url ri:value="{_html.escape(src, quote=True)}"/>' if _is_url(src)
           else f'<ri:attachment ri:filename="{_html.escape(os.path.basename(src), quote=True)}"/>')
    return f'<ac:image ac:width="{IMG_WIDTH}" ac:alt="{_html.escape(alt, quote=True)}">{ref}</ac:image>'


def _anchor(name: str) -> str:
    return f'<ac:structured-macro ac:name="anchor"><ac:parameter ac:name="">{name}</ac:parameter></ac:structured-macro>'


def _toc(lines: list[str]) -> str:
    """Оглавление из заголовков ## и ### (### — вложенным списком); метки toc-N ставит md_to_storage над заголовками."""
    heads = [(3 if x.startswith("### ") else 2, x.split(" ", 1)[1].strip()) for x in lines if x.startswith(("## ", "### "))]
    out, open3 = ["<ul>"], False
    for n, (lvl, text) in enumerate(heads, 1):
        plain = re.sub(r"[*`]", "", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text))
        link = (f'<ac:link ac:anchor="toc-{n}"><ac:plain-text-link-body><![CDATA[{plain}]]>'
                f'</ac:plain-text-link-body></ac:link>')
        if lvl == 3 and not open3:
            out[-1] = out[-1].removesuffix("</li>")
            out.append("<ul>"); open3 = True
        elif lvl == 2 and open3:
            out.append("</ul></li>"); open3 = False
        out.append(f"<li>{link}</li>")
    if open3:
        out.append("</ul></li>")
    out.append("</ul>")
    return "".join(out)


def md_to_storage(md: str) -> str:
    """Простой markdown → Confluence storage XHTML: ##/###, **bold**, `код`,
    [ссылки](url), [TOC] — оглавление, - и 1. списки, | таблицы, > цитаты, абзацы. `# титул` пропускается.
    Строка только из картинок `![подпись](файл.png)` — картинки в ряд: локальный файл — вложение страницы
    (грузит conf publish), http(s) — внешний адрес."""
    lines = md.splitlines()
    out, i = [], 0
    toc, n_h = any(x.strip() == "[TOC]" for x in lines), 0
    while i < len(lines):
        ln = lines[i]
        if not ln.strip():
            i += 1
            continue
        if ln.startswith("# "):
            i += 1
            continue
        if ln.strip() == "[TOC]":  # оглавление: ссылки на метки над заголовками ## и ### (не макрос toc —
            # тот ведёт ровно на заголовок, и его закрывает закреплённая шапка Confluence)
            out.append(_toc(lines))
            i += 1
            continue
        if ln.startswith("### ") or ln.startswith("## "):
            lvl = 3 if ln.startswith("### ") else 2
            if toc:  # метка — отдельной строкой над заголовком: по ссылке заголовок встаёт ниже шапки
                n_h += 1
                out.append(f'<p>{_anchor(f"toc-{n_h}")}</p>')
            out.append(f"<h{lvl}>{_inline(ln[lvl + 1:].strip())}</h{lvl}>")
            i += 1
            continue
        if ln.strip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            body = []
            for ri, cells in enumerate(rows):
                tag = "th" if ri == 0 else "td"
                body.append("<tr>" + "".join(f"<{tag}>{_inline(c)}</{tag}>" for c in cells) + "</tr>")
            out.append("<table><tbody>" + "".join(body) + "</tbody></table>")
            continue
        if ln.startswith(">"):  # цитата: подряд идущие строки «> …» — один блок, строки через перенос
            block = []
            while i < len(lines) and lines[i].startswith(">"):
                block.append(_inline(lines[i][1:].strip()))
                i += 1
            out.append("<blockquote><p>" + "<br/>".join(block) + "</p></blockquote>")
            continue
        if re.match(r"^\s*[-*] ", ln):
            items = []
            while i < len(lines) and re.match(r"^\s*[-*] ", lines[i]):
                items.append(f"<li>{_inline(re.sub(r'^\s*[-*] ', '', lines[i]))}</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        if re.match(r"^\s*\d+\. ", ln):
            items = []
            while i < len(lines) and re.match(r"^\s*\d+\. ", lines[i]):
                items.append(f"<li>{_inline(re.sub(r'^\s*\d+\. ', '', lines[i]))}</li>")
                i += 1
            out.append("<ol>" + "".join(items) + "</ol>")
            continue
        if _IMG_LINE.fullmatch(ln):
            out.append("<p>" + " ".join(_image(a, src) for a, src in _IMG.findall(ln)) + "</p>")
            i += 1
            continue
        out.append(f"<p>{_inline(ln.strip())}</p>")
        i += 1
    return "".join(out)


def _validate_attachment_name(name: str) -> None:
    if (not name or "/" in name or "\\" in name
            or any(ord(char) < 0x20 or ord(char) == 0x7F or char == '"' for char in name)):
        raise ValueError("недопустимое имя вложения")


def _upload(pid: str, name: str, data: bytes) -> str:
    """Вложение страницы: есть с таким именем — новая версия, нет — новое. Возвращает «added»/«updated»."""
    _validate_attachment_name(name)
    q = urllib.parse.urlencode({"filename": name})
    hit = _req("CONFLUENCE", f"/rest/api/content/{pid}/child/attachment?{q}").get("results") or []
    url = _base("CONFLUENCE") + f"/rest/api/content/{pid}/child/attachment" + (f"/{hit[0]['id']}/data" if hit else "")
    b = "----atl" + os.urandom(8).hex()
    body = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"; filename*=UTF-8\'\'{urllib.parse.quote(name)}\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
    hdrs = {**_headers("CONFLUENCE"), "X-Atlassian-Token": "no-check", "Content-Type": f"multipart/form-data; boundary={b}"}
    with urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST", headers=hdrs), timeout=120):
        pass
    return "updated" if hit else "added"


def _space_titles(space: str, cap: int = 1000) -> list[str]:
    """Заголовки страниц пространства (для автоссылок): постранично по CQL, не больше cap."""
    titles, start = [], 0
    while len(titles) < cap:
        q = urllib.parse.urlencode({"cql": f'space = "{space}" and type = page', "limit": "200", "start": str(start)})
        res = _req("CONFLUENCE", f"/rest/api/content/search?{q}").get("results") or []
        titles += [r.get("title", "") for r in res if r.get("title")]
        if len(res) < 200:
            break
        start += 200
    return titles


def _child_titles(pid: str) -> list[str]:
    out, start = [], 0
    while True:
        res = _req("CONFLUENCE", f"/rest/api/content/{pid}/child/page?limit=200&start={start}").get("results") or []
        out += [r.get("title", "") for r in res if r.get("title")]
        if len(res) < 200:
            return out
        start += 200


def conf_structure(ref: str) -> int:
    """Подсказка: пора ли группировать дочерние страницы раздела (порог и типы в structure_check.py)."""
    import structure_check
    pid = conf_page_id(ref)
    name = _req("CONFLUENCE", f"/rest/api/content/{pid}").get("title", ref)
    print(structure_check.report(structure_check.analyze(name, _child_titles(pid))))
    return 0


def conf_publish(path: str, parent: str, title: str | None, dry: bool, linkify: bool = True) -> int:
    document = Path(path).resolve(strict=True)
    md = document.read_text(encoding="utf-8")
    if not title:
        m = re.search(r"^# (.+)$", md, re.M)
        title = m.group(1).strip() if m else os.path.splitext(os.path.basename(path))[0]
    storage = md_to_storage(md)
    base_dir = document.parent
    images = []
    remaining_bytes = MAX_TOTAL_IMAGE_BYTES
    sources = md_images(md)
    for src in sources:
        _validate_attachment_name(os.path.basename(src))
    for src in sources:
        snapshot = _local_image_snapshot(base_dir, src, remaining_bytes)
        images.append(snapshot)
        remaining_bytes -= len(snapshot[1])
    names = [name for name, _, _ in images]
    if len(set(names)) != len(names):
        raise SystemExit("у картинок совпадают имена файлов — вложения страницы различаются только по имени")
    if dry:
        print(f"TITLE: {title}\n{storage}")
        for _, _, image_path in images:
            print(f"вложение: {image_path}")
        return 0
    parent_id = conf_page_id(parent)
    space = (_req("CONFLUENCE", f"/rest/api/content/{parent_id}?expand=space").get("space") or {}).get("key")
    if linkify:
        import confluence_linkify
        titles = _space_titles(space)
        storage, linked, unresolved = confluence_linkify.linkify_storage(
            storage, lambda text, fuzzy=True: confluence_linkify.best_title(text, titles, fuzzy))
        if linked:
            print(f"ссылок на страницы: {len(linked)}")
        for u in unresolved:
            print(f"! страница «{u}» не найдена в пространстве {space}: название осталось текстом")
    q = urllib.parse.urlencode({"cql": f'space = "{space}" and title = "{title}"', "limit": "1"})
    hit = _req("CONFLUENCE", f"/rest/api/content/search?{q}").get("results") or []
    def attach(pid):
        for name, data, _ in images:
            print(f"вложение {_upload(pid, name, data)}: {name}")

    if hit:
        pid = hit[0]["id"]
        attach(pid)  # сначала файлы: оборвётся загрузка — текст страницы останется прежним, без ссылок в пустоту
        ver = (_req("CONFLUENCE", f"/rest/api/content/{pid}?expand=version").get("version") or {}).get("number", 0) + 1
        _req("CONFLUENCE", f"/rest/api/content/{pid}", method="PUT", payload={
            "id": pid, "type": "page", "title": title, "version": {"number": ver},
            "body": {"storage": {"value": storage, "representation": "storage"}}})
        print(f"updated: {title} id={pid} v{ver}")
    else:
        d = _req("CONFLUENCE", "/rest/api/content", payload={
            "type": "page", "title": title, "space": {"key": space},
            "ancestors": [{"id": int(parent_id)}],
            "body": {"storage": {"value": storage, "representation": "storage"}}})
        pid = d.get("id")
        print(f"created: {title} id={pid}")
        try:  # новой странице вложения можно дать только после создания
            attach(pid)
        except Exception:
            print(f"! страница создана, но не все картинки загружены — повторите conf publish: догрузит недостающие")
            raise
    import structure_check
    res = structure_check.analyze(title, _child_titles(parent_id))
    if res["verdict"] != "не трогать":
        print("СТРУКТУРА: " + structure_check.report(dict(res, section="родитель")).replace("\n", "\n  "))
    return 0


# ---------- CLI ----------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Jira/Confluence CLI (stdlib): чтение задач и страниц, публикация md")
    sub = p.add_subparsers(dest="svc", required=True)

    pj = sub.add_parser("jira", help="Jira")
    sj = pj.add_subparsers(dest="cmd", required=True)
    ji = sj.add_parser("issue", help="карточка задачи")
    ji.add_argument("key")
    ji.add_argument("--comments", action="store_true")
    ji.add_argument("--json", action="store_true")
    js = sj.add_parser("search", help="поиск по JQL")
    js.add_argument("jql")
    js.add_argument("--limit", type=int, default=20)
    js.add_argument("--json", action="store_true")

    pc = sub.add_parser("conf", help="Confluence")
    sc = pc.add_subparsers(dest="cmd", required=True)
    cp = sc.add_parser("page", help="страница: текст (или --storage)")
    cp.add_argument("ref", help="id, URL или точный заголовок")
    cp.add_argument("--storage", action="store_true")
    cp.add_argument("--json", action="store_true")
    ct = sc.add_parser("tree", help="дерево дочерних страниц")
    ct.add_argument("ref")
    ct.add_argument("--depth", type=int, default=2)
    cs = sc.add_parser("search", help="поиск (текст или cql:<выражение>)")
    cs.add_argument("query")
    cs.add_argument("--limit", type=int, default=20)
    cb = sc.add_parser("publish", help="md → страница (создать/обновить по заголовку)")
    cb.add_argument("file")
    cb.add_argument("--parent", required=True, help="id/URL родительской страницы")
    cb.add_argument("--title")
    cb.add_argument("--dry", action="store_true")
    cb.add_argument("--no-linkify", action="store_true", help="не превращать названия страниц в ссылки")
    cr = sc.add_parser("structure", help="пора ли группировать дочерние страницы раздела")
    cr.add_argument("ref")

    a = p.parse_args(argv)
    if a.svc == "jira":
        return jira_issue(a.key, a.comments, a.json) if a.cmd == "issue" else jira_search(a.jql, a.limit, a.json)
    if a.cmd == "page":
        return conf_page(a.ref, a.storage, a.json)
    if a.cmd == "tree":
        return conf_tree(a.ref, a.depth)
    if a.cmd == "search":
        return conf_search(a.query, a.limit)
    if a.cmd == "structure":
        return conf_structure(a.ref)
    return conf_publish(a.file, a.parent, a.title, a.dry, not a.no_linkify)


if __name__ == "__main__":
    raise SystemExit(main())
