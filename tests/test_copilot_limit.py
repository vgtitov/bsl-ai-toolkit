"""Дневной лимит Copilot — не ответ: отдельный код выхода адаптера и переход к следующему звену цепочки."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


@pytest.fixture(autouse=True)
def _isolated_pause(monkeypatch, tmp_path):
    """Пауза Copilot лежит в домашней папке разработчика: тесты не должны её писать и читать."""
    monkeypatch.setenv("AI_TOOLKIT_LIMIT_SKIP_DIR", str(tmp_path / "limit_skip"))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def adapter():
    return _load("copilot_adapter")


@pytest.mark.parametrize("text", [
    "Please try again later.",
    "You've used your daily chat limit. Please try again later. Upgrade to keep going",
    "You have reached your limit for today.",
    "Вы достигли дневного лимита сообщений. Попробуйте позже",
    "Исчерпан суточный лимит чата",
])
def test_limit_phrases_detected(adapter, text):
    assert adapter.is_limit(text)


def test_normal_and_long_answers_are_not_limit(adapter):
    assert not adapter.is_limit("Нашёл два дефекта: запрос в цикле и пустое исключение.")
    assert not adapter.is_limit("")
    long_review = "В коде есть проверка daily chat limit для клиента. " * 20       # ревью про лимиты в чужом коде
    assert not adapter.is_limit(long_review)


def test_main_returns_limit_exit_code(adapter, monkeypatch, capsys):
    def boom(*a, **k):
        raise adapter.LimitError("You've used your daily chat limit.")
    monkeypatch.setattr(adapter, "ask", boom)
    monkeypatch.setattr(sys, "argv", ["copilot_adapter.py", "вопрос"])
    assert adapter.main() == adapter.EXIT_LIMIT == 75
    assert "Лимит Copilot" in capsys.readouterr().err


def test_second_opinion_skips_limit_and_names_reason(monkeypatch, tmp_path):
    so = _load("second_opinion")
    fake = tmp_path / "fake_copilot.py"
    fake.write_text("import sys\nsys.stderr.write('limit')\nprint('You used your daily chat limit.')\nsys.exit(75)\n",
                    encoding="utf-8")
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_CMD", f'"{sys.executable}" "{fake}"')
    assert so.copilot("вопрос") is None                     # текст лимита не принят за ответ
    assert "лимит" in so.COPILOT_LAST_WHY.lower()


def test_second_opinion_still_takes_normal_answer(monkeypatch, tmp_path):
    so = _load("second_opinion")
    fake = tmp_path / "ok_copilot.py"
    fake.write_text("print('P1: 0, P2: 0')\n", encoding="utf-8")
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_CMD", f'"{sys.executable}" "{fake}"')
    assert "P1: 0" in so.copilot("вопрос")
    assert so.COPILOT_LAST_WHY == ""


class _Btn:
    def __init__(self, page):
        self.page = page
        self.first = self

    def count(self):
        return 1

    def is_enabled(self):
        return self.page.woken

    def click(self):
        self.page.clicked = self.page.woken


class _Box:
    def __init__(self, page):
        self.page = page
        self.keys = []

    def press(self, key):
        self.keys.append(key)
        if key == "Backspace":
            self.page.woken = True                 # настоящие клавиши включают Send
        if key == "Enter":
            self.page.entered = True


class _Page:
    def __init__(self, woken=False, has_button=True):
        self.woken, self.clicked, self.entered, self.has_button = woken, False, False, has_button

    def get_by_role(self, role, name=None):
        return _Btn(self) if self.has_button else type("Z", (), {"count": lambda s: 0})()


def test_send_wakes_disabled_button_then_clicks(adapter, monkeypatch):
    monkeypatch.setattr(adapter.time, "sleep", lambda s: None)
    page = _Page()
    box = _Box(page)
    adapter._send(page, box, wait_s=1)
    assert box.keys == ["End", "Space", "Backspace"] and page.clicked and not page.entered


def test_send_enabled_button_needs_no_keys(adapter, monkeypatch):
    monkeypatch.setattr(adapter.time, "sleep", lambda s: None)
    page = _Page(woken=True)
    box = _Box(page)
    adapter._send(page, box)
    assert box.keys == [] and page.clicked


def test_send_without_button_presses_enter(adapter):
    page = _Page(has_button=False)
    box = _Box(page)
    adapter._send(page, box)
    assert page.entered


def test_limit_phrase_lists_do_not_drift(adapter):
    so = _load("second_opinion")
    assert so.LIMIT_PHRASES == adapter.LIMIT_PHRASES and so.LIMIT_MAX == adapter.LIMIT_MAX == 500


def test_second_opinion_is_limit_threshold():
    so = _load("second_opinion")
    assert so.is_limit("You've used your daily chat limit.")
    assert not so.is_limit("Диф чист. " + "try again later " * 40)          # длиннее 500 знаков: это не страница лимита


def test_pause_skips_copilot_without_calling_it(monkeypatch, tmp_path):
    so = _load("second_opinion")
    monkeypatch.setenv("AI_TOOLKIT_LIMIT_SKIP_DIR", str(tmp_path / "skip"))
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_CMD", f'"{sys.executable}" -c "raise SystemExit(99)"')
    so.set_pause("copilot")
    assert so.paused_until("copilot") > 0
    assert so.copilot("вопрос") is None and "пауза" in so.COPILOT_LAST_WHY     # звали бы процесс, был бы код 99, не пауза


def test_limit_text_with_exit_zero_is_not_an_answer(monkeypatch, tmp_path):
    so = _load("second_opinion")
    monkeypatch.setenv("AI_TOOLKIT_LIMIT_SKIP_DIR", str(tmp_path / "skip"))
    fake = tmp_path / "lim.py"
    fake.write_text("print('You have reached your limit. Try again later.')\n", encoding="utf-8")
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_CMD", f'"{sys.executable}" "{fake}"')
    assert so.copilot("вопрос") is None and so.paused_until("copilot") > 0


def test_hints_name_variables_and_commands_without_values(monkeypatch):
    so = _load("second_opinion")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("AI_TOOLKIT_COPILOT_CMD", raising=False)
    monkeypatch.setattr(so, "COPILOT_PROFILE", Path("/nonexistent/profile"))
    monkeypatch.setattr(so.shutil, "which", lambda x: "/bin/uv" if x == "uv" else None)
    h = so.hints()
    assert h.startswith("Что сделать: ")
    assert "codex login" in h and "OPENROUTER_API_KEY" in h and "copilot_setup.py --login" in h


def test_chain_ignores_codex_limit_text(monkeypatch):
    so = _load("second_opinion")
    monkeypatch.delenv("AI_TOOLKIT_COPILOT_CMD", raising=False)
    monkeypatch.setattr(so, "copilot_cmd", lambda: "")
    chain = (("notrain", lambda p, f: "You've used your daily chat limit."),)
    who, body = so.ask("q", chain=chain, codex=lambda *a, **k: "usage: try again later", risk="normal")
    assert who == ""                                        # лимит с кодом 0 не принят ни за ответ звена, ни за ответ Codex


def test_default_model_switches_inside_copilot_only_if_menu_choice_missing(adapter, monkeypatch, capsys):
    attempted, keys = [], []
    def select(page, model):
        attempted.append(model)
        if model != "quick":
            raise adapter.ModelUnavailable(model)
    monkeypatch.setattr(adapter, "_select_model", select)
    page = type("Page", (), {"keyboard": type("Keys", (), {"press": keys.append})()})()
    assert adapter._choose_model(page, None) == "quick"
    assert attempted == ["gpt-latest", "think-deeper", "quick"]
    assert keys == ["Escape", "Escape"]
    assert "TOOLKIT_COPILOT_MODE:quick" in capsys.readouterr().err


def test_explicit_copilot_mode_never_silently_substituted(adapter, monkeypatch):
    attempted = []
    def select(page, model):
        attempted.append(model)
        raise adapter.ModelUnavailable(model)
    monkeypatch.setattr(adapter, "_select_model", select)
    with pytest.raises(adapter.ModelUnavailable):
        adapter._choose_model(None, "gpt-latest")
    assert attempted == ["gpt-latest"]


# DISCIPLINE_ALLOW_TEST_EDIT: #130 covers the observed accessibility menu without a live Copilot session.
class _MenuItem:
    def __init__(self, label, visible=True, blocked=False):
        self.label, self.visible, self.blocked, self.clicks = label, visible, blocked, 0
        self.first = self

    def wait_for(self, **_):
        return None

    def is_visible(self):
        return self.visible

    def click(self, **kwargs):
        assert "force" not in kwargs
        self.clicks += 1
        if self.blocked:
            raise RuntimeError("blocked")


class _MenuItems:
    def __init__(self, items):
        self.items = items
        self.first = items[0] if items else _MenuItem("missing", False)

    def count(self):
        return len(self.items)

    def nth(self, index):
        return self.items[index]


class _Selector:
    def __init__(self, label="GPT-5, Model Selector", expanded=True, blocked=False):
        self.label, self.expanded, self.blocked, self.clicks = label, expanded, blocked, 0

    def get_attribute(self, name, **_):
        if name == "aria-label":
            return self.label
        return "true" if self.expanded else "false"

    def click(self, **kwargs):
        assert "force" not in kwargs
        self.clicks += 1
        if self.blocked:
            raise RuntimeError("blocked")


class _ModelPage:
    def __init__(self, labels, *, selector_label="GPT-5, Model Selector", selector_expanded=True,
                 selector_blocked=False, blocked_label=None):
        self.selector = _Selector(selector_label, expanded=selector_expanded, blocked=selector_blocked)
        self.items = [_MenuItem(label, blocked=label == blocked_label) for label in labels]
        self.keyboard = type("Keys", (), {"press": lambda _self, _key: None})()

    def get_by_role(self, role, name):
        if role == "button":
            assert name.search(self.selector.label)
            return self.selector
        assert role == "menuitem"
        return next((item for item in self.items if name.search(item.label)), _MenuItem("missing", False))

    def locator(self, _items, has_text=None):
        if has_text is None:
            return _MenuItems(self.items)
        return _MenuItems([item for item in self.items if has_text.search(item.label)])


@pytest.mark.parametrize(
    ("selector_label", "requested"),
    [("Auto, Model Selector", "auto"), ("GPT-5, Model Selector", "quick")],
)
def test_selector_suffix_accepts_current_and_other_model_labels(adapter, monkeypatch, selector_label, requested):
    page = _ModelPage(["Quick response"], selector_label=selector_label)
    monkeypatch.setattr(adapter, "_visible", lambda item: item.is_visible())
    adapter._select_model(page, requested)
    if requested == "auto":
        assert page.selector.clicks == 0
    else:
        assert page.selector.clicks == 0 and page.items[0].clicks == 1


def test_explicit_auto_returns_before_any_click_or_menu_query(adapter):
    page = _ModelPage([], selector_label="Auto, Model Selector")
    assert adapter._choose_model(page, "auto") == "auto"
    assert page.selector.clicks == 0


@pytest.mark.parametrize("labels, auto_only", [
    (["Auto"], True),
    (["Auto Decides how long to think"], True),
    (["Auto", "Unrelated option"], False),
])
def test_exact_visible_menu_count_controls_auto_only_marker(adapter, monkeypatch, labels, auto_only):
    page = _ModelPage(labels)
    monkeypatch.setattr(adapter, "_visible", lambda item: item.visible)
    with pytest.raises(adapter.ModelUnavailable) as error:
        adapter._choose_model(page, "quick")
    assert error.value.auto_only is auto_only
    assert sum(item.clicks for item in page.items) == 0


@pytest.mark.parametrize("labels, auto_only", [(["Auto"], True), (["Auto", "Unrelated option"], False)])
def test_default_gpt_path_keeps_auto_only_semantics(adapter, monkeypatch, labels, auto_only):
    page = _ModelPage(labels)
    monkeypatch.setattr(adapter, "_visible", lambda item: item.visible)
    with pytest.raises(adapter.ModelUnavailable) as error:
        adapter._choose_model(page, None)
    assert error.value.auto_only is auto_only
    assert sum(item.clicks for item in page.items) == 0


def test_present_named_request_clicks_its_item(adapter, monkeypatch):
    page = _ModelPage(["Auto", "Quick response"])
    monkeypatch.setattr(adapter, "_visible", lambda item: item.visible)
    assert adapter._choose_model(page, "quick") == "quick"
    assert page.items[1].clicks == 1 and page.items[0].clicks == 0


def test_non_auto_unavailable_keeps_exit_76(adapter, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["copilot_adapter.py", "--model", "quick", "synthetic"])
    monkeypatch.setattr(adapter, "ask", lambda *_args, **_kwargs: (_ for _ in ()).throw(adapter.ModelUnavailable("quick")))
    assert adapter.main() == adapter.EXIT_MODEL == 76
    assert "недоступен" in capsys.readouterr().err


def test_obstructed_selector_is_not_model_absence_or_force_click(adapter):
    page = _ModelPage(["Quick response"], selector_expanded=False, selector_blocked=True)
    with pytest.raises(adapter.SelectorObstructed):
        adapter._select_model(page, "quick")
    assert page.selector.clicks == 1


def test_obstructed_model_option_is_not_absent_or_force_clicked(adapter, monkeypatch):
    page = _ModelPage(["Quick response"], blocked_label="Quick response")
    monkeypatch.setattr(adapter, "_visible", lambda item: item.visible)
    with pytest.raises(adapter.ModelOptionObstructed):
        adapter._select_model(page, "quick")
    assert page.items[0].clicks == 1


def test_second_opinion_review_auto_only_exit_76_warns_without_accepting_payload(monkeypatch, tmp_path, capsys):
    so = _load("second_opinion")
    fake = tmp_path / "exit_76.py"
    fake.write_text("import sys\nprint('fake-review-payload')\nprint('TOOLKIT_COPILOT_MENU:AUTO_ONLY', file=sys.stderr)\nprint('raw-adapter-detail', file=sys.stderr)\nsys.exit(76)\n", encoding="utf-8")
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "a.txt").write_text("before\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"], check=True)
    (repo / "a.txt").write_text("after\n", encoding="utf-8")
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_CMD", f'"{sys.executable}" "{fake}"')
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("AI_TOOLKIT_NOTRAIN", raising=False)
    monkeypatch.setattr(so, "find_codex", lambda: None)
    assert so.main(["review", "--repo", str(repo), "--base", "HEAD", "--risk", "low"]) == 2
    output = capsys.readouterr()
    assert "только Auto" in output.err
    assert "fake-review-payload" not in output.out + output.err
    assert "raw-adapter-detail" not in output.out + output.err

def test_copilot_cli_accepts_env_without_requiring_command_override(adapter, monkeypatch, capsys):
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_MODEL", "quick")
    monkeypatch.setattr(sys, "argv", ["copilot_adapter.py", "вопрос"])
    seen = []
    def ask(_prompt, **kwargs):
        seen.append(kwargs["model"])
        return "ответ"
    monkeypatch.setattr(adapter, "ask", ask)
    assert adapter.main() == 0
    assert seen == ["quick"]
    assert capsys.readouterr().out == "ответ\n"


def test_second_opinion_reports_missing_model_without_echoing_stderr(monkeypatch, tmp_path, capsys):
    so = _load("second_opinion")
    fake = tmp_path / "fake_missing.py"
    fake.write_text("import sys\nprint('private-opaque-debug', file=sys.stderr)\nsys.exit(76)\n", encoding="utf-8")
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_CMD", f'"{sys.executable}" "{fake}"')
    assert so.copilot("synthetic") is None
    assert "модель" in so.COPILOT_LAST_WHY
    streams = capsys.readouterr()
    assert "модель" in streams.err and "private-opaque-debug" not in streams.out + streams.err


def test_second_opinion_reports_in_provider_fallback_separately_from_answer(monkeypatch, tmp_path, capsys):
    so = _load("second_opinion")
    fake = tmp_path / "fake_fallback.py"
    fake.write_text("import sys\nprint('TOOLKIT_COPILOT_MODE:quick', file=sys.stderr)\nprint('result')\n", encoding="utf-8")
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_CMD", f'"{sys.executable}" "{fake}"')
    assert so.copilot("synthetic").strip() == "result"
    streams = capsys.readouterr()
    assert "quick" in streams.err and not streams.out


def test_copilot_cli_flag_precedes_invalid_env(adapter, monkeypatch, capsys):
    monkeypatch.setenv("AI_TOOLKIT_COPILOT_MODEL", "not-a-mode")
    monkeypatch.setattr(sys, "argv", ["copilot_adapter.py", "--model", "think-deeper", "вопрос"])
    seen = []
    def ask(_prompt, **kwargs):
        seen.append(kwargs["model"])
        return "ответ"
    monkeypatch.setattr(adapter, "ask", ask)
    assert adapter.main() == 0 and seen == ["think-deeper"]
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["copilot_adapter.py", "вопрос"])
    assert adapter.main() == 78 and seen == ["think-deeper"]
    assert "not-a-mode" not in capsys.readouterr().err


def test_copilot_technical_failure_is_not_model_absence(adapter, monkeypatch):
    attempted = []
    def select(_page, model):
        attempted.append(model)
        raise TimeoutError("page navigated before menu opened")
    monkeypatch.setattr(adapter, "_select_model", select)
    with pytest.raises(TimeoutError):
        adapter._choose_model(None, None)
    assert attempted == ["gpt-latest"]


def test_second_opinion_explicit_probe_returns_error_when_unavailable(monkeypatch, capsys):
    so = _load("second_opinion")
    monkeypatch.setattr(so, "copilot_cmd", lambda: "local-command")
    monkeypatch.setattr(so, "probe_copilot", lambda: (False, "configured, login needed"))
    assert so.status(probe=True) == 1
    assert "НЕ ПРОЙДЕНА" in capsys.readouterr().out
    assert so.status() == 0


def test_copilot_login_failure_is_distinct_from_missing_model(adapter, monkeypatch, capsys):
    monkeypatch.delenv("AI_TOOLKIT_COPILOT_MODEL", raising=False)
    monkeypatch.setattr(sys, "argv", ["copilot_adapter.py", "вопрос"])
    def denied(_prompt, **_kwargs):
        raise adapter.AuthError("private-opaque-debug")
    monkeypatch.setattr(adapter, "ask", denied)
    assert adapter.main() == 77
    err = capsys.readouterr().err
    assert "--login" in err and "private-opaque-debug" not in err
