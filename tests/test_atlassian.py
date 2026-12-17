# -*- coding: utf-8 -*-
"""atlassian.py: чистые функции — md→storage, разбор ссылок на страницы, html→текст."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import atlassian  # noqa: E402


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
    import pytest
    _fake_conf(monkeypatch, [], [])
    up = []
    monkeypatch.setattr(atlassian, "_upload", lambda pid, p: up.append((pid, os.path.basename(p))) or "added")
    (tmp_path / "s.png").write_bytes(b"png")
    f = tmp_path / "p.md"
    f.write_text("# Страница\n![Снимок](s.png)\n", encoding="utf-8")
    atlassian.conf_publish(str(f), "99", None, False)
    assert up == [("7", "s.png")]
    f.write_text("# Страница\n![Нет](none.png)\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        atlassian.conf_publish(str(f), "99", None, False)
    assert len(up) == 1  # без файла страница не публикуется


def test_publish_existing_page_uploads_before_text(monkeypatch, tmp_path):
    import pytest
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
    def boom(pid, p):
        order.append("file")
        raise OSError("413")
    monkeypatch.setattr(atlassian, "_upload", boom)
    (tmp_path / "s.png").write_bytes(b"png")
    f = tmp_path / "p.md"
    f.write_text("# Страница\n![Снимок](s.png)\n", encoding="utf-8")
    with pytest.raises(OSError):
        atlassian.conf_publish(str(f), "99", None, False, linkify=False)
    assert order == ["file"]  # загрузка упала — текст страницы не тронут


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
