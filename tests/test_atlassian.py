# -*- coding: utf-8 -*-
"""atlassian.py: чистые функции — md→storage, разбор ссылок на страницы, html→текст."""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import atlassian  # noqa: E402


VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic"


def test_md_to_storage_basics():
    md = "# Титул\n## Раздел\n### Под\nтекст **жирный** и `код`\n- пункт\n\n| А | Б |\n|---|---|\n| 1 | 2 |\n"
    out = atlassian.md_to_storage(md)
    assert "Титул" not in out  # h1 — титул страницы, в тело не идёт
    assert "<h2>Раздел</h2>" in out and "<h3>Под</h3>" in out
    assert "<strong>жирный</strong>" in out and "<code>код</code>" in out
    assert "<ul><li>пункт</li></ul>" in out
    assert "<table><tbody><tr><th>А</th><th>Б</th></tr><tr><td>1</td><td>2</td></tr></tbody></table>" in out


def test_md_link_and_escape():
    out = atlassian.md_to_storage("[лист](https://e.x/a b?x=1&y=2) и a<b\n")
    assert '<a href="https://e.x/a%20b?x=1&amp;y=2">лист</a>' in out
    assert "a&lt;b" in out


def test_conf_page_id_parsing(monkeypatch):
    # числовой id и оба вида URL разбираются без сети
    assert atlassian.conf_page_id("123456789") == "123456789"
    assert atlassian.conf_page_id("https://c.x/pages/viewpage.action?pageId=123") == "123"
    assert atlassian.conf_page_id("https://c.x/spaces/AD/pages/456/T") == "456"


def test_html_to_text():
    txt = atlassian.html_to_text("<h2>З</h2><p>а&nbsp;б</p><table><tr><td>1</td><td>2</td></tr></table>")
    assert "З" in txt and "а б" in txt
    assert "1 | 2" in txt


def test_headers_bearer_and_basic(monkeypatch):
    monkeypatch.setenv("JIRA_PAT", "t0k")
    monkeypatch.delenv("JIRA_USER", raising=False)
    assert atlassian._headers("JIRA")["Authorization"] == "Bearer t0k"
    monkeypatch.setenv("JIRA_USER", "u@e.x")
    assert atlassian._headers("JIRA")["Authorization"].startswith("Basic ")


def _fake_conf(monkeypatch, space_titles, children):
    """Подмена сетевых вызовов Confluence: пространство из space_titles, у родителя 99 дети children."""
    sent = {}

    def req(kind, path, payload=None, method=None):
        if "/child/page" in path:
            return {"results": [{"title": t} for t in children]}
        if "expand=space" in path:
            return {"space": {"key": "SP"}}
        if "cql=" in path and "title+%3D" in path:
            return {"results": []}
        if "cql=" in path:
            return {"results": [{"title": t} for t in space_titles]}
        if method == "PUT" or (payload and "body" in payload):
            sent["payload"] = payload
            return {"id": "7"}
        return {}

    monkeypatch.setattr(atlassian, "_req", req)
    monkeypatch.setattr(atlassian, "conf_page_id", lambda ref: "99")
    return sent


def test_publish_links_quoted_page_title(monkeypatch, tmp_path, capsys):
    sent = _fake_conf(monkeypatch, ["Журнал решений"], [])
    f = tmp_path / "p.md"
    f.write_text("# Страница\nСм. страницу «Журнал решений» и «Нет такой страницы»\n", encoding="utf-8")
    atlassian.conf_publish(str(f), "99", None, False)
    body = sent["payload"]["body"]["storage"]["value"]
    assert 'ri:content-title="Журнал решений"' in body
    assert "«Нет такой страницы»" in body
    atlassian.conf_publish(str(f), "99", None, False, linkify=False)
    assert "ac:link" not in sent["payload"]["body"]["storage"]["value"]


def test_publish_structure_hint_only_for_mixed_big_section(monkeypatch, tmp_path, capsys):
    mixed = ["Архитектура обмена", "Решение по справочникам", "Итоги встречи 01.10", "Технический проект модуля",
             "Технический проект сервиса", "Контракт API", "Задача разработчику", "Постановка аналитику",
             "План и риски"]
    _fake_conf(monkeypatch, [], mixed)
    f = tmp_path / "p.md"
    f.write_text("# Страница\nтекст\n", encoding="utf-8")
    atlassian.conf_publish(str(f), "99", None, False)
    assert "СТРУКТУРА" in capsys.readouterr().out
    _fake_conf(monkeypatch, [], ["Постановка 1", "Постановка 2", "План"])
    atlassian.conf_publish(str(f), "99", None, False)
    assert "СТРУКТУРА" not in capsys.readouterr().out


def test_md_images_line_becomes_attachments():
    md = "текст ![не картинка](a.png) в абзаце\n![Сегодня](img/01.png) ![Календарь](02.png)\n![веб](https://e.x/p.png)\n"
    out = atlassian.md_to_storage(md)
    assert '<ac:image ac:width="320" ac:alt="Сегодня"><ri:attachment ri:filename="01.png"/></ac:image>' in out
    assert '<ri:attachment ri:filename="02.png"/>' in out
    assert '<ri:url ri:value="https://e.x/p.png"/>' in out
    assert "ac:image" not in out.split("</p>")[0]  # картинка внутри текста — не трогаем
    assert atlassian.md_images(md) == ["img/01.png", "02.png"]


def test_publish_uploads_images_and_refuses_missing(monkeypatch, tmp_path, capsys):
    _fake_conf(monkeypatch, [], [])
    up = []
    monkeypatch.setattr(atlassian, "_upload", lambda pid, name, data: up.append((pid, name)) or "added")
    (tmp_path / "s.png").write_bytes(VALID_PNG)
    f = tmp_path / "p.md"
    f.write_text("# Страница\n![Снимок](s.png)\n", encoding="utf-8")
    atlassian.conf_publish(str(f), "99", None, False)
    assert up == [("7", "s.png")]
    f.write_text("# Страница\n![Нет](none.png)\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        atlassian.conf_publish(str(f), "99", None, False)
    assert len(up) == 1  # без файла страница не публикуется


def test_publish_existing_page_uploads_before_text(monkeypatch, tmp_path):
    order = []
    def req(kind, path, payload=None, method=None):
        if "expand=space" in path:
            return {"space": {"key": "SP"}}
        if "title+%3D" in path:
            return {"results": [{"id": "5"}]}
        if "expand=version" in path:
            return {"version": {"number": 1}}
        if method == "PUT":
            order.append("text")
        return {"results": []}
    monkeypatch.setattr(atlassian, "_req", req)
    monkeypatch.setattr(atlassian, "conf_page_id", lambda ref: "99")
    def boom(pid, name, data):
        order.append("file")
        raise OSError("413")
    monkeypatch.setattr(atlassian, "_upload", boom)
    (tmp_path / "s.png").write_bytes(VALID_PNG)
    f = tmp_path / "p.md"
    f.write_text("# Страница\n![Снимок](s.png)\n", encoding="utf-8")
    with pytest.raises(OSError):
        atlassian.conf_publish(str(f), "99", None, False, linkify=False)
    assert order == ["file"]  # загрузка упала — текст страницы не тронут


def test_publish_refuses_image_outside_document_directory(monkeypatch, tmp_path):
    document_dir = tmp_path / "document"
    outside = tmp_path / "outside.png"
    document_dir.mkdir()
    outside.write_bytes(VALID_PNG)
    page = document_dir / "page.md"
    page.write_text(f"# Страница\n![Снимок]({outside})\n", encoding="utf-8")
    api_calls = []

    def api_call(*args, **kwargs):
        api_calls.append("api")
        pytest.fail("API called before image validation")

    monkeypatch.setattr(atlassian, "_req", api_call)
    with pytest.raises(SystemExit, match="каталога документа|недопустимый путь картинки"):
        atlassian.conf_publish(str(page), "99", None, False)
    assert api_calls == []


def test_publish_refuses_image_symlink_resolved_outside_document_directory(monkeypatch, tmp_path):
    document_dir = tmp_path / "document"
    outside = tmp_path / "outside.png"
    document_dir.mkdir()
    outside.write_bytes(VALID_PNG)
    (document_dir / "linked.png").symlink_to(outside)
    page = document_dir / "page.md"
    page.write_text("# Страница\n![Снимок](linked.png)\n", encoding="utf-8")
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before image validation"))
    with pytest.raises(SystemExit, match="каталога документа|символическ"):
        atlassian.conf_publish(str(page), "99", None, False)


def test_publish_refuses_unrecognized_local_image_content(monkeypatch, tmp_path):
    page = tmp_path / "page.md"
    (tmp_path / "s.png").write_bytes(b"not an image")
    page.write_text("# Страница\n![Снимок](s.png)\n", encoding="utf-8")
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before image validation"))
    with pytest.raises(SystemExit, match="тип изображения"):
        atlassian.conf_publish(str(page), "99", None, False)


@pytest.mark.parametrize("filename", ["s.txt", "s.jpg"])
def test_publish_refuses_unapproved_or_mismatched_local_image_type(monkeypatch, tmp_path, filename):
    page = tmp_path / "page.md"
    (tmp_path / filename).write_bytes(VALID_PNG)
    page.write_text(f"# Страница\n![Снимок]({filename})\n", encoding="utf-8")
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before image validation"))
    with pytest.raises(SystemExit, match="тип изображения"):
        atlassian.conf_publish(str(page), "99", None, False)


def test_publish_rejects_internal_image_symlink_alias(monkeypatch, tmp_path):
    (tmp_path / "real.png").write_bytes(VALID_PNG)
    (tmp_path / "alias.png").symlink_to(tmp_path / "real.png")
    page = tmp_path / "page.md"
    page.write_text("# Страница\n![Снимок](alias.png)\n", encoding="utf-8")
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before image validation"))
    with pytest.raises(SystemExit, match="symlink|символическ"):
        atlassian.conf_publish(str(page), "99", None, False)


def test_publish_upload_uses_bounded_snapshot_after_source_change(monkeypatch, tmp_path):
    sent = _fake_conf(monkeypatch, [], [])
    image = tmp_path / "nested" / "approved.png"
    image.parent.mkdir()
    image.write_bytes(VALID_PNG)
    page = tmp_path / "page.md"
    page.write_text("# Страница\n![Снимок](nested/approved.png)\n", encoding="utf-8")
    uploads = []

    def upload(pid, name, data):
        uploads.append((pid, name, data))
        image.write_bytes(b"changed-after-preflight")
        return "added"

    monkeypatch.setattr(atlassian, "_upload", upload)
    atlassian.conf_publish(str(page), "99", None, False)
    assert uploads == [("7", "approved.png", VALID_PNG)]
    assert sent["payload"]["body"]["storage"]["value"]


def test_publish_enforces_per_file_snapshot_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(atlassian, "MAX_IMAGE_BYTES", 16)
    image = tmp_path / "s.png"
    image.write_bytes(VALID_PNG + b"x" * 16)
    page = tmp_path / "page.md"
    page.write_text("# Страница\n![Снимок](s.png)\n", encoding="utf-8")
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before image validation"))
    with pytest.raises(SystemExit, match="размер|лимит"):
        atlassian.conf_publish(str(page), "99", None, False)


def test_publish_enforces_total_snapshot_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(atlassian, "MAX_TOTAL_IMAGE_BYTES", 32)
    for name in ("a.png", "b.png"):
        (tmp_path / name).write_bytes(VALID_PNG + b"x" * 12)
    page = tmp_path / "page.md"
    page.write_text("# Страница\n![A](a.png) ![B](b.png)\n", encoding="utf-8")
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before image validation"))
    with pytest.raises(SystemExit, match="общий размер|лимит"):
        atlassian.conf_publish(str(page), "99", None, False)


def test_publish_refuses_nonregular_image_after_open(monkeypatch, tmp_path):
    (tmp_path / "s.png").mkdir()
    page = tmp_path / "page.md"
    page.write_text("# Страница\n![Снимок](s.png)\n", encoding="utf-8")
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before image validation"))
    with pytest.raises(SystemExit, match="нет файла картинки"):
        atlassian.conf_publish(str(page), "99", None, False)


def test_publish_opens_regular_image_nonblocking_under_document_root(monkeypatch, tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX descriptor contract")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "s.png").write_bytes(VALID_PNG)
    page = tmp_path / "page.md"
    page.write_text("# Страница\n![Снимок](nested/s.png)\n", encoding="utf-8")
    calls = []
    original_open = atlassian.os.open

    def tracked_open(path, flags, mode=0o777, *, dir_fd=None):
        calls.append((path, flags, dir_fd))
        if dir_fd is None:
            return original_open(path, flags, mode)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(atlassian.os, "open", tracked_open)
    monkeypatch.setattr(atlassian.os, "supports_dir_fd", set(atlassian.os.supports_dir_fd) | {tracked_open})
    atlassian.conf_publish(str(page), "99", None, True)
    assert any(dir_fd is not None for _, _, dir_fd in calls)
    assert any(flags & os.O_NONBLOCK for _, flags, _ in calls)
    assert any(flags & os.O_DIRECTORY and flags & os.O_NOFOLLOW for _, flags, _ in calls)


def test_publish_fails_closed_without_posix_descriptor_guards(monkeypatch, tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX descriptor contract")
    (tmp_path / "s.png").write_bytes(VALID_PNG)
    monkeypatch.setattr(atlassian.os, "O_NOFOLLOW", None, raising=False)
    with pytest.raises(SystemExit, match="недоступно на этой платформе"):
        atlassian._open_local_image(tmp_path, tmp_path / "s.png", atlassian.Path("s.png"), "s.png")


@pytest.mark.parametrize("src", ["/absolute.png", r"\\server\share.png", r"C:\image.png",
                                  r"nested\..\image.png", r"nested\image.png:stream"])
def test_windows_image_path_rejects_ambiguous_forms(src):
    with pytest.raises(SystemExit, match="путь картинки"):
        atlassian._windows_relative_image_path(src)


@pytest.mark.parametrize("root,candidate,allowed", [
    (r"\\?\C:\Docs", r"\\?\C:\Docs\img.png", True),
    (r"\\?\C:\Docs", r"\\?\C:\docs-other\img.png", False),
    (r"\\?\C:\Docs", r"\\?\D:\Docs\img.png", False),
    (r"\\?\C:" + "\\", r"\\?\C:\docs\img.png", True),
    (r"\\?\C:\Docs", r"\\?\C:\docs\img.png", False),
])
def test_windows_handle_path_boundary(root, candidate, allowed):
    assert atlassian._windows_path_is_under(root, candidate) is allowed


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows Win32 handles")
def test_windows_conf_publish_accepts_real_regular_image(monkeypatch, tmp_path):
    image = tmp_path / "s.png"
    image.write_bytes(VALID_PNG)
    page = tmp_path / "page.md"
    page.write_text("# Synthetic\n![Image](s.png)\n", encoding="utf-8")
    uploads = []

    def req(kind, path, payload=None, method=None):
        if "expand=space" in path:
            return {"space": {"key": "SP"}}
        if path == "/rest/api/content":
            return {"id": "7"}
        if "child/page" in path or "cql=" in path:
            return {"results": []}
        return {}

    monkeypatch.setattr(atlassian, "conf_page_id", lambda ref: "99")
    monkeypatch.setattr(atlassian, "_req", req)
    monkeypatch.setattr(atlassian, "_upload", lambda pid, name, data: uploads.append((pid, name, data)) or "added")
    assert atlassian.conf_publish(str(page), "99", None, False, linkify=False) == 0
    assert uploads == [("7", "s.png", VALID_PNG)]


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows Win32 handles")
def test_windows_conf_publish_rejects_real_junction_without_attachment_api_calls(monkeypatch, tmp_path):
    try:
        import ctypes
        ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError):
        pytest.fail("BLOCKED RELEASE: Windows Win32 capability probe unavailable")
    target = tmp_path / "target"
    target.mkdir()
    image = target / "real.png"
    image.write_bytes(VALID_PNG)
    junction = tmp_path / "junction"
    page = tmp_path / "page.md"
    try:
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
            check=False, capture_output=True,
        )
        if result.returncode != 0:
            pytest.fail("BLOCKED RELEASE: native junction creation unavailable")
        attrs = getattr(os.lstat(junction), "st_file_attributes", 0)
        if not attrs & 0x00000400:
            pytest.fail("BLOCKED RELEASE: junction lacks reparse attribute")
        page.write_text("# Synthetic\n![Image](junction/real.png)\n", encoding="utf-8")
        api_calls = []

        def api_call(*args, **kwargs):
            api_calls.append("api")
            pytest.fail("attachment API called")

        monkeypatch.setattr(atlassian, "_req", api_call)
        monkeypatch.setattr(atlassian, "_upload", api_call)
        with pytest.raises(SystemExit, match="символическая|нет файла|недоступно"):
            atlassian.conf_publish(str(page), "99", None, False)
        assert api_calls == []
    finally:
        if os.path.lexists(junction):
            junction.rmdir()
        if page.exists():
            page.unlink()
        if image.exists():
            image.unlink()
        if target.exists():
            target.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows Win32 handles")
def test_windows_conf_publish_rejects_real_junction_target_outside_document(monkeypatch, tmp_path):
    try:
        import ctypes
        ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError):
        pytest.fail("BLOCKED RELEASE: Windows Win32 capability probe unavailable")
    document_dir = tmp_path / "document"
    document_dir.mkdir()
    target = tmp_path / "outside-target"
    target.mkdir()
    image = target / "real.png"
    image.write_bytes(VALID_PNG)
    junction = document_dir / "outside-link"
    page = document_dir / "page.md"
    try:
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
            check=False, capture_output=True,
        )
        if result.returncode != 0:
            pytest.fail("BLOCKED RELEASE: native junction creation unavailable")
        if not getattr(os.lstat(junction), "st_file_attributes", 0) & 0x00000400:
            pytest.fail("BLOCKED RELEASE: junction lacks reparse attribute")
        page.write_text("# Synthetic\n![Image](outside-link/real.png)\n", encoding="utf-8")
        api_calls = []

        def api_call(*args, **kwargs):
            api_calls.append("api")
            pytest.fail("attachment API called")

        monkeypatch.setattr(atlassian, "_req", api_call)
        monkeypatch.setattr(atlassian, "_upload", api_call)
        with pytest.raises(SystemExit, match="символическая|нет файла|недоступно|вне каталога"):
            atlassian.conf_publish(str(page), "99", None, False)
        assert api_calls == []
    finally:
        if os.path.lexists(junction):
            junction.rmdir()
        if page.exists():
            page.unlink()
        if image.exists():
            image.unlink()
        if target.exists():
            target.rmdir()
        if document_dir.exists():
            document_dir.rmdir()


@pytest.mark.parametrize("name", ['bad"name.png', "bad\nname.png", "bad\\name.png"])
def test_upload_rejects_unsafe_attachment_name_before_api(monkeypatch, name):
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before filename validation"))
    with pytest.raises(ValueError, match="имя вложения"):
        atlassian._upload("7", name, VALID_PNG)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permits quote and backslash filenames")
def test_publish_rejects_unsafe_attachment_name_before_api(monkeypatch, tmp_path):
    name = 'bad"slash\\name.png'
    (tmp_path / name).write_bytes(VALID_PNG)
    page = tmp_path / "page.md"
    page.write_text(f"# Страница\n![Картинка]({name})\n", encoding="utf-8")
    api_calls = []

    def fail_api(*args, **kwargs):
        api_calls.append((args, kwargs))
        pytest.fail("API called before filename validation")

    monkeypatch.setattr(atlassian, "_req", fail_api)
    monkeypatch.setattr(atlassian, "_upload", fail_api)
    with pytest.raises(ValueError, match="имя вложения"):
        atlassian.conf_publish(str(page), "99", None, False, linkify=False)
    assert api_calls == []


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows path rules")
def test_windows_publish_rejects_invalid_attachment_path_before_api(monkeypatch, tmp_path):
    page = tmp_path / "page.md"
    page.write_text("# Synthetic\n![Image](C:/outside.png)\n", encoding="utf-8")
    api_calls = []

    def fail_api(*args, **kwargs):
        api_calls.append((args, kwargs))
        pytest.fail("API called before Windows path validation")

    monkeypatch.setattr(atlassian, "_req", fail_api)
    monkeypatch.setattr(atlassian, "_upload", fail_api)
    with pytest.raises(SystemExit, match="путь картинки"):
        atlassian.conf_publish(str(page), "99", None, False, linkify=False)
    assert api_calls == []


def test_publish_does_not_touch_later_file_after_total_budget(monkeypatch, tmp_path):
    monkeypatch.setattr(atlassian, "MAX_TOTAL_IMAGE_BYTES", len(VALID_PNG) - 1)
    (tmp_path / "a.png").write_bytes(VALID_PNG)
    (tmp_path / "b.png").write_bytes(VALID_PNG)
    page = tmp_path / "page.md"
    page.write_text("# Страница\n![A](a.png) ![B](b.png)\n", encoding="utf-8")
    calls = []
    original = atlassian._local_image_snapshot

    def snapshot(document_dir, src, remaining_bytes):
        calls.append(src)
        return original(document_dir, src, remaining_bytes)

    monkeypatch.setattr(atlassian, "_local_image_snapshot", snapshot)
    monkeypatch.setattr(atlassian, "_req", lambda *args, **kwargs: pytest.fail("API called before image validation"))
    with pytest.raises(SystemExit, match="общий размер|лимит"):
        atlassian.conf_publish(str(page), "99", None, False)
    assert calls == ["a.png"]


def test_md_blockquote_lines_one_block():
    out = atlassian.md_to_storage("> первая `{x}`\n> вторая\n\nабзац")
    assert out == "<blockquote><p>первая <code>{x}</code><br/>вторая</p></blockquote><p>абзац</p>"


def test_md_toc_links_to_anchors_above_headings():
    out = atlassian.md_to_storage("# T\n\n[TOC]\n\n## Один **жирно**\n\nа\n\n### Под\n\n## Два")
    link = '<ac:link ac:anchor="toc-{}"><ac:plain-text-link-body><![CDATA[{}]]></ac:plain-text-link-body></ac:link>'
    anchor = '<p><ac:structured-macro ac:name="anchor"><ac:parameter ac:name="">toc-{}</ac:parameter></ac:structured-macro></p>'
    assert out.startswith("<ul><li>" + link.format(1, "Один жирно") + "<ul><li>" + link.format(2, "Под")
                          + "</li></ul></li><li>" + link.format(3, "Два") + "</li></ul>")
    assert anchor.format(1) + "<h2>Один <strong>жирно</strong></h2>" in out
    assert anchor.format(2) + "<h3>Под</h3>" in out
    assert "anchor" not in atlassian.md_to_storage("## Без оглавления")  # без [TOC] меток нет
