#!/usr/bin/env python3
"""Адаптер к M365 Copilot (веб) через Playwright под залогиненной сессией: для second_opinion.py.
С явным выбором режима (не оставляет случайный режим предыдущего чата). Сохранённая сессия, окно для входа один раз,
дальше сам. Нужны Playwright (подтягивает `uv run --with playwright`) и установленный Microsoft Edge: адаптер
работает через него, браузер скачивать не нужно. Необязательный: без него цепочка второго мнения идёт дальше.

Подключение к цепочке: AI_TOOLKIT_COPILOT_CMD="uv run --with playwright python <путь>/scripts/copilot_adapter.py -"
(запрос читается со STDIN, ответ в STDOUT, вложения как --file).

Разовая авторизация (нужен браузер, делает человек):
    ! python scripts/copilot_adapter.py --login

Окно браузера: в обычной работе скрыто (headless) у всех. Окно открывается само только когда нужен человек: до первого
входа (нет сохранённой сессии) и при ошибке аутентификации (сессия истекла, страница входа Microsoft). Человек входит,
сессия сохраняется, вопрос повторяется скрыто. Принудительно показывать окно всегда: --visible или AI_TOOLKIT_COPILOT_VISIBLE=1.
Не открывать окно входа никогда (сервер, CI): AI_TOOLKIT_COPILOT_NO_LOGIN_WINDOW=1 (на Linux без DISPLAY окно не открывается).

Спросить:
    python scripts/copilot_adapter.py "текст вопроса" [--model gpt-latest|auto|quick|think-deeper]
                                      [--out файл.md] [--continue] [--visible]
                                      [--wait-timeout 180]

Без настройки сначала пробуется актуальный GPT. Если в меню аккаунта такого пункта нет, адаптер
явно выбирает Think deeper, затем Quick response, и сообщает о замене в stderr. В Auto сам не переходит.
Чтобы закрепить режим, задайте --model или AI_TOOLKIT_COPILOT_MODEL; CLI важнее окружения.
Явно выбранный режим не подменяется. Ошибка входа, лимит и технический сбой не означают,
что модель отсутствует. Запрос отправляется только после выбора режима.

⚠ Селекторы завязаны на текущую вёрстку m365.cloud.microsoft/chat. Если Microsoft поменяет
UI — сломается здесь первым; чинить по образцу accessibility-дампа страницы
(при поломке обновлять MODEL_MENU_LABEL/GPT_SUBMENU_TRIGGER/локаторы).

Кроссплатформенно (mac/win): профиль и пути из pathlib/HOME, без хардкода.
Запрос уходит в корпоративный M365 Copilot вашей организации; решение, какие данные туда можно, за вами.
"""
import argparse
import contextlib
import os
import re
import sys
import time
from pathlib import Path

PROFILE_DIR = Path.home() / ".cache" / "ai_toolkit_copilot_profile"
COPILOT_URL = "https://m365.cloud.microsoft/chat"

# Верхнеуровневый radio-список селектора модели (см. память
# m365-copilot-basic-capability-boundary про Auto).
MODEL_MENU_LABEL = {
    "auto": "Auto",
    "quick": "Quick response",
    "think-deeper": "Think deeper",
}
# "gpt-latest" — НЕ в MODEL_MENU_LABEL: у него нет статичного текста-метки, он выбирается
# ПОЗИЦИЕЙ внутри подменю "GPT" (см. _select_model) — первый пункт = самая новая версия.
GPT_SUBMENU_TRIGGER = "GPT"
ALL_MODELS = [*MODEL_MENU_LABEL, "gpt-latest"]
DEFAULT_MODEL = "gpt-latest"
MODEL_FALLBACKS = (DEFAULT_MODEL, "think-deeper", "quick")
EXIT_MODEL = 76
EXIT_AUTH = 77
EXIT_CONFIG = 78

EXIT_LIMIT = 75      # дневной лимит Copilot: отдельный код, вызывающий переходит к следующему звену цепочки
AUTO_ONLY_MARKER = "TOOLKIT_COPILOT_MENU:AUTO_ONLY"
# Страница отвечает обычным текстом, а не ошибкой: «You've used your daily chat limit. Please try again later.
# Upgrade to keep going». Фразы en и ru, регистр не важен; список общий с operkontur-work-bundle (copilot_delegate).
LIMIT_PHRASES = ("daily chat limit", "reached your limit", "try again later", "upgrade to keep going", "used your daily",
                 "дневной лимит", "достигли лимита", "достигли дневного лимита", "суточный лимит", "повторите попытку позже")
LIMIT_MAX = 500      # длиннее: это ревью, которое случайно говорит про лимиты, а не сообщение страницы


class LimitError(RuntimeError):
    """Copilot ответил сообщением о лимите. Это не ответ на вопрос."""


def is_limit(text: str) -> bool:
    """Короткий ответ-заглушка про лимит. Список фраз общий с scripts/second_opinion.py (тест сверяет)."""
    t = (text or "").strip().casefold()
    return 0 < len(t) < LIMIT_MAX and any(ph in t for ph in LIMIT_PHRASES)


_STOP_MARKERS = ("\nMessage Copilot", "\nAI-generated content may be incorrect")

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def read_stdin_utf8() -> str:
    """Вопрос со STDIN как UTF-8 (байты): на Windows locale-декодирование (cp1251, cp866) превращает кириллицу в мусор."""
    raw = sys.stdin.buffer.read()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        import locale
        return raw.decode(locale.getpreferredencoding(False), errors="replace")


# ─────────────────────────────────────────────────────────────────────────────
# Чистое ядро (без Playwright) — tests/test_copilot_delegate.py
# ─────────────────────────────────────────────────────────────────────────────

def extract_last_answer(page_text: str) -> str:
    """Полный текст страницы (боковая панель + история + новый ответ) → текст
    ТОЛЬКО последнего ответа Copilot. Ищет последнее "Copilot said:", режет на
    первом попавшемся футере (поле ввода/дисклеймер)."""
    marker = "Copilot said:"
    idx = page_text.rfind(marker)
    if idx == -1:
        return ""
    answer = page_text[idx + len(marker):]
    cut = len(answer)
    for stop in _STOP_MARKERS:
        pos = answer.find(stop)
        if pos != -1:
            cut = min(cut, pos)
    return answer[:cut].strip()


_PROGRESS_RX = __import__("re").compile(
    r"^(in progress|sorting it out|thinking|reasoning|working on it|searching|generating|"
    r"looking|analy[sz]ing|gathering|reviewing)\b.{0,60}(…|\.\.\.)$", __import__("re").I | __import__("re").S)


def is_progress(answer: str) -> bool:
    """Статус «думаю» вместо ответа: одна короткая строка вида «In progress…»."""
    a = answer.strip()
    return len(a) < 80 and "\n" not in a and bool(_PROGRESS_RX.match(a))


# ─────────────────────────────────────────────────────────────────────────────
# Playwright-обёртки
# ─────────────────────────────────────────────────────────────────────────────

# Все локаторы ниже (get_by_role name=...) завязаны на АНГЛИЙСКИЙ текст UI Copilot.
# M365 рендерит интерфейс на языке Windows/аккаунта пользователя — на узле, где он не
# английский (напр. Server PC/homepc: RU), те же локаторы молча не находят элементы, хотя
# сессия рабочая (поймано вживую 05.08.2026 на homepc: страница грузится, "Message Copilot"
# не находится, потому что реальное имя — "Сообщение для Copilot"). Чинить локали по одной
# строкой — тупик (в UI минимум два места: textbox + Model Selector, и это лишь то, что уже
# нашли). Вместо этого форсируем locale/Accept-Language контекста — M365 подчиняется им и
# отдаёт английский UI независимо от языка ОС/аккаунта (проверено вживую на homepc: без
# этого — русский, с этим — "Message Copilot"/"Model Selector" на месте).
_BROWSER_LOCALE = "en-US"
_ACCEPT_LANGUAGE = {"Accept-Language": "en-US,en;q=0.9"}


LOCK_WAIT_S = 1200          # ждать чужой запрос не дольше 20 мин


class _ProfileLock:
    """Один браузерный профиль = один запрос за раз (04.10.2026: две сессии одновременно звали
    second_opinion → «Failed to create a ProcessSingleton», ревью падало вместо ожидания).
    fcntl.flock на файле рядом с профилем; на Windows (без fcntl) — без блокировки, как раньше."""

    def __init__(self, wait_s: float = LOCK_WAIT_S):
        self.wait_s, self.fh = wait_s, None

    def __enter__(self):
        try:
            import fcntl
        except ImportError:
            return self
        PROFILE_DIR.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(PROFILE_DIR.parent / (PROFILE_DIR.name + ".lock"), "a+")
        end = time.monotonic() + self.wait_s              # монотонные часы: перевод системных не влияет
        while True:
            try:
                fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                left = end - time.monotonic()
                if left <= 0:
                    self.fh.close()
                    self.fh = None
                    raise RuntimeError("профиль Copilot занят другим запросом дольше "
                                       f"{self.wait_s / 60:.0f} мин — повтори позже")
                time.sleep(min(5.0, left))

    def __exit__(self, *exc):
        if self.fh is not None:
            self.fh.close()                  # закрытие снимает flock
        return False


def _new_context(p, headless):
    return p.chromium.launch_persistent_context(
        str(PROFILE_DIR), headless=headless, channel="msedge", no_viewport=True,
        locale=_BROWSER_LOCALE, extra_http_headers=_ACCEPT_LANGUAGE)


def do_login():
    from playwright.sync_api import sync_playwright
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    print("Открываю браузер. Войди в M365 своей рабочей учёткой, потом вернись сюда.")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE_DIR), headless=False, channel="msedge",
            args=["--start-maximized"], no_viewport=True,
            locale=_BROWSER_LOCALE, extra_http_headers=_ACCEPT_LANGUAGE)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(COPILOT_URL)
        deadline = time.time() + 300
        ok = False
        while time.time() < deadline:
            try:
                visible = page.get_by_role("textbox", name="Message Copilot").is_visible()
            except Exception:
                visible = False
            if visible:
                ok = True
                break
            time.sleep(2)
        ctx.close()
    if ok:
        print(f"✅ Сессия сохранена в {PROFILE_DIR}.")
        return 0
    print("⚠ Не увидел готового чата за 5 мин. Запусти ещё раз и доведи логин.")
    return 1


class ModelUnavailable(RuntimeError):
    """Пункт не появился в открытом меню, запрос ещё не отправлялся."""

    def __init__(self, model: str, auto_only: bool = False):
        super().__init__(model)
        self.auto_only = auto_only


class SelectorObstructed(RuntimeError):
    """Селектор модели нельзя открыть, запрос ещё не отправлялся."""


class ModelOptionObstructed(RuntimeError):
    """Пункт модели виден, но его нельзя выбрать, запрос ещё не отправлялся."""


def _visible(option, timeout=3000):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    try:
        option.wait_for(state="visible", timeout=timeout)
    except PlaywrightTimeout:
        return False
    return True


_SELECTOR_SUFFIX = re.compile(r"(?:^|,\s*)Model Selector$")
_AUTO_MENU_ITEM = re.compile(r"^Auto(?:\s|$)")


def _auto_only_menu(page) -> bool:
    """Только один видимый пункт Auto означает, что меню действительно Auto-only."""
    items = page.locator(_ITEMS)
    visible_count = sum(items.nth(index).is_visible() for index in range(items.count()))
    auto = page.get_by_role("menuitem", name=_AUTO_MENU_ITEM).first
    return visible_count == 1 and _visible(auto)


def _unavailable(page, model: str) -> ModelUnavailable:
    return ModelUnavailable(model, auto_only=model != "auto" and _auto_only_menu(page))


def _select_model(page, model: str) -> None:
    selector = page.get_by_role("button", name=_SELECTOR_SUFFIX)
    if model == "auto" and selector.get_attribute("aria-label", timeout=5000) == "Auto, Model Selector":
        return
    if selector.get_attribute("aria-expanded", timeout=5000) != "true":
        try:
            selector.click(timeout=5000)
        except Exception as error:
            raise SelectorObstructed from error
    # Отсутствие открытого меню — технический сбой, а не повод сменить режим.
    page.locator(_ITEMS).first.wait_for(state="visible", timeout=5000)
    if model == DEFAULT_MODEL:
        trigger = page.get_by_role("menuitem", name=re.compile(r"^" + re.escape(GPT_SUBMENU_TRIGGER) + r"(?:\s|$)")).first
        if not _visible(trigger):
            raise _unavailable(page, model)
        trigger.focus(timeout=5000)
        page.keyboard.press("ArrowRight")
        gpt = page.locator(_ITEMS, has_text=re.compile(r"^\s*GPT-"))
        if not _visible(gpt.first):
            raise _unavailable(page, model)
        deeper = gpt.filter(has_text="Think deeper").first
        (deeper if _visible(deeper) else gpt.first).click(timeout=5000)
        return
    option = page.locator(_ITEMS, has_text=re.compile(r"^\s*" + re.escape(MODEL_MENU_LABEL[model]))).first
    if not _visible(option):
        raise _unavailable(page, model)
    try:
        option.click(timeout=5000)
    except Exception as error:
        raise ModelOptionObstructed from error


def _choose_model(page, requested: str | None) -> str:
    candidates = (requested,) if requested is not None else MODEL_FALLBACKS
    for index, model in enumerate(candidates):
        try:
            _select_model(page, model)
        except ModelUnavailable:
            if index == len(candidates) - 1:
                raise
            page.keyboard.press("Escape")
            continue
        if index:
            print(f"TOOLKIT_COPILOT_MODE:{model}", file=sys.stderr, flush=True)
        return model
    raise AssertionError("no Copilot model candidates")


_ITEMS = '[role="menuitemradio"], [role="menuitem"]'


_FILE_OK = {".md", ".txt", ".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".json", ".html", ".png", ".jpg", ".jpeg"}


def _prepare_files(files) -> tuple:
    """Файлы для загрузки в чат (кнопка «Upload images and files», проверено 19.10.2026: .md читает целиком).
    Архивы Copilot не принимает; код и прочий текст (.bsl, .diff, .py, .sql, .yaml…) копируем с суффиксом .txt."""
    import atexit, shutil, tempfile
    tmp = Path(tempfile.mkdtemp(prefix="copilot-files-"))
    atexit.register(shutil.rmtree, tmp, True)          # копии (в т.ч. приватных документов) не остаются в temp (ревью 19.10)
    out = []
    for f in files or []:
        f = Path(f).expanduser()
        if f.suffix.lower() in (".zip", ".7z", ".rar", ".tar", ".gz"):
            raise RuntimeError(f"архив {f.name} Copilot не принимает: распакуй и передай файлы по отдельности")
        dst = tmp / (f.name if f.suffix.lower() in _FILE_OK else f.name + ".txt")
        if dst.exists():                                # два файла с одним именем из разных каталогов (ревью 19.10)
            dst = tmp / f"{len(out) + 1}_{dst.name}"
        shutil.copy2(f, dst)
        out.append(str(dst))
    return tmp, out


class AuthError(RuntimeError):
    """Нужен вход человека: страница входа Microsoft вместо чата (сессия истекла или не выполнена)."""


_LOGIN_URL = re.compile(r"login\.(microsoftonline|live)\.com|/oauth2/|/signin|/login", re.I)


def _headless_default() -> bool:
    return os.environ.get("AI_TOOLKIT_COPILOT_VISIBLE") != "1"


def _can_show_window() -> bool:
    if os.environ.get("AI_TOOLKIT_COPILOT_NO_LOGIN_WINDOW") == "1":
        return False
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return True


def _login_visible(reason: str) -> bool:
    """Окно входа для человека. Сообщения идут в stderr, чтобы не попасть в ответ на stdout."""
    print(f"⚠ {reason} Открываю окно для входа.", file=sys.stderr)
    with contextlib.redirect_stdout(sys.stderr):
        return do_login() == 0


def ask(prompt: str, model: str | None = None, new_chat: bool = True,
        headless: bool | None = None, wait_timeout: int = 180, files=None) -> str:
    """Скрытый режим по умолчанию. Окно показывается до первого входа и при ошибке аутентификации, после входа
    вопрос повторяется скрыто (один раз). headless=False показывает окно всегда."""
    if model is not None and model not in ALL_MODELS:
        raise ValueError(f"неизвестная модель {model!r}, доступно: {ALL_MODELS}")
    if headless is None:
        headless = _headless_default()
    if not _can_show_window():
        headless = True                     # сервер, CI, Linux без DISPLAY: окно показать нельзя ни при каких настройках
    if not PROFILE_DIR.exists():
        if not _can_show_window() or not _login_visible("Нет сохранённой сессии M365 Copilot."):
            raise AuthError("Нет сессии. Сначала войдите в Copilot. Запустите copilot_adapter.py --login.")
    try:
        return _ask_once(prompt, model, new_chat, headless, wait_timeout, files)
    except AuthError:
        if not _can_show_window():
            raise AuthError("Вход в Copilot не подтверждён. Запустите copilot_adapter.py --login.") from None
        if not _login_visible("Сессия M365 Copilot недействительна (ошибка входа)."):
            raise AuthError("Вход в Copilot не завершён. Запустите copilot_adapter.py --login.") from None
        return _ask_once(prompt, model, new_chat, headless, wait_timeout, files)


def _send(page, box, wait_s: float = 8.0) -> None:
    """Отправка. 24.09.2026: Enter больше не отправляет, нужна кнопка Send. 05.11.2026: в скрытом режиме fill не
    шлёт настоящих событий ввода и Send остаётся disabled. Ждём enabled, при необходимости «будим» поле реальными
    клавишами и ждём снова; кнопки нет совсем: Enter."""
    send = page.get_by_role("button", name="Send")

    def enabled_within(sec: float) -> bool:
        end = time.time() + sec
        while time.time() < end:
            try:
                if send.count() and send.first.is_enabled():
                    return True
            except Exception:
                pass
            time.sleep(0.3)
        return False

    if not enabled_within(1.5) and send.count():
        box.press("End"); box.press("Space"); box.press("Backspace")
        enabled_within(wait_s)
    if send.count():
        send.first.click()
    else:
        box.press("Enter")


def _ask_once(prompt: str, model: str | None, new_chat: bool, headless: bool, wait_timeout: int, files=None) -> str:
    from playwright.sync_api import sync_playwright
    with _ProfileLock(), sync_playwright() as p:
        ctx = _new_context(p, headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(COPILOT_URL)
        try:
            # 24.09.2026: вход идёт через редирект login.microsoftonline и обратно, чат появляется за 25–40 с
            # wait_for рвётся на навигации редиректа («execution context destroyed»), поэтому опрос
            # 24.09.2026: SSO через раз виснет на «Trying to sign you in» (login.microsoftonline
            # …/reprocess) — через 30 с на странице входа заходим на Copilot заново, до 4 раз.
            ready, err, end, since, tries = False, "", time.time() + 180, time.time(), 0
            while time.time() < end and not ready:
                try:
                    ready = page.get_by_role("textbox", name="Message Copilot").count() > 0
                except Exception as e:           # страница как раз перезагружается
                    err = str(e)[:120]
                if not ready and _LOGIN_URL.search(page.url or ""):
                    try:                       # форма входа ждёт логин или пароль: без человека не пройти, не ждём три минуты
                        needs_human = page.locator("input[name=loginfmt], input[type=password]").count() > 0
                    except Exception:
                        needs_human = False
                    if needs_human:
                        raise AuthError(f"страница входа Microsoft ждёт логин или пароль; url={page.url[:70]}")
                if not ready and tries >= 2 and time.time() - since > 30 and _LOGIN_URL.search(page.url or ""):
                    raise AuthError(f"страница входа Microsoft не пропускает без человека (выбор учётки, MFA, пароль); url={page.url[:70]}")
                if not ready:
                    if "login.microsoftonline" in page.url and time.time() - since > 30 and tries < 4:
                        tries += 1; since = time.time()
                        try:
                            page.goto(COPILOT_URL)
                        except Exception as e:
                            err = str(e)[:120]
                    time.sleep(3)
            if not ready:
                shot = Path.home() / ".ai-toolkit" / "reviews" / "copilot-fail.png"
                shot.parent.mkdir(parents=True, exist_ok=True)
                try:                            # снимок страницы входа, только владельцу (0600 с момента создания)
                    import os as _os
                    data = page.screenshot()
                    fd = _os.open(shot, _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)
                    with _os.fdopen(fd, "wb") as fh:
                        fh.write(data)
                except Exception:
                    pass
                if _LOGIN_URL.search(page.url or ""):
                    raise AuthError(f"страница входа Microsoft вместо чата; url={page.url[:70]}; снимок {shot}")
                raise RuntimeError(f"{err or 'нет поля ввода'}; url={page.url[:70]}; снимок {shot}")
        except Exception as e:
            ctx.close()
            if isinstance(e, AuthError):
                raise
            raise RuntimeError(
                f"Не дождался чата M365 Copilot ({str(e)[:120]}; сессия протухла?). "
                "Повтори: ! python scripts/copilot_adapter.py --login")

        if new_chat:
            new_chat_btn = page.get_by_role("button", name="New chat")
            if new_chat_btn.count():
                new_chat_btn.first.click()

        time.sleep(3)                       # чат дорисовывается после редиректа, элементы пересоздаются
        for attempt in range(3):            # 24.09.2026: «element was detached from the DOM» на первом клике
            try:
                _choose_model(page, model)
                break
            except ModelUnavailable:
                ctx.close()
                raise
            except SelectorObstructed:
                ctx.close()
                raise
            except ModelOptionObstructed:
                ctx.close()
                raise
            except Exception:
                if attempt == 2:
                    raise
                page.keyboard.press("Escape"); time.sleep(3)

        tmpdir = None
        if files:
            tmpdir, paths = _prepare_files(files)
            page.locator("input[type=file]").first.set_input_files(paths)
            total_kb = sum(Path(x).stat().st_size for x in paths) // 1024
            time.sleep(6 + 2 * len(paths) + total_kb // 40)   # загрузка вложений (19.10: 4 файла 380 КБ за 12 с не успели)

        box = page.get_by_role("textbox", name="Message Copilot")
        box.click()
        box.fill(prompt)
        _send(page, box)

        deadline = time.time() + wait_timeout
        last_text, stable_since = "", None
        while time.time() < deadline:
            time.sleep(2)
            cur = page.locator("main").inner_text()
            # 24.09.2026: Think deeper подолгу держит статус «In progress…/Sorting it out…», текст
            # стоит на месте, и прежняя проверка «4 с без изменений» принимала статус за ответ.
            busy = (not extract_last_answer(cur) or is_progress(extract_last_answer(cur))
                    or page.get_by_role("button", name="Stop generating").count() > 0)
            if cur == last_text and not busy:
                if stable_since is None:
                    stable_since = time.time()
                elif time.time() - stable_since >= 6:
                    break
            else:
                stable_since = None
            last_text = cur

        answer = extract_last_answer(last_text)
        if is_limit(answer):
            ctx.close()
            raise LimitError(answer.strip()[:200])
        try:                                    # подсказки-кнопки после ответа («Предложи ещё варианты»)
            chips = {b.inner_text().strip() for b in page.get_by_role("button").all()}
            lines = answer.rstrip().split("\n")
            while lines and (not lines[-1].strip() or lines[-1].strip() in chips):
                lines.pop()
            answer = "\n".join(lines)
        except Exception:
            pass
        ctx.close()
        return answer


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prompt", nargs="?", help="текст вопроса Copilot")
    ap.add_argument("--login", action="store_true")
    ap.add_argument("--model", choices=ALL_MODELS)
    ap.add_argument("--continue", dest="continue_chat", action="store_true",
                     help="не начинать новый чат, продолжить последний открытый")
    ap.add_argument("--headless", action="store_true", help="скрытый режим (теперь по умолчанию, оставлено для совместимости)")
    ap.add_argument("--visible", action="store_true", help="всегда показывать окно браузера")
    ap.add_argument("--wait-timeout", type=int, default=180)
    ap.add_argument("--out", help="сохранить ответ в файл (кроме stdout)")
    ap.add_argument("--file", action="append", default=[], metavar="ПУТЬ",
                    help="приложить файл к вопросу (повторять); Copilot читает его целиком, лимит 28 тыс. знаков не касается")
    a = ap.parse_args()

    if a.login:
        return do_login()
    if a.prompt == "-":
        a.prompt = read_stdin_utf8()
    if not a.prompt:
        ap.error("нужен текст вопроса (или - для STDIN) либо --login")

    model = a.model or os.environ.get("AI_TOOLKIT_COPILOT_MODEL", "").strip() or None
    if model is not None and model not in ALL_MODELS:
        print("Некорректный AI_TOOLKIT_COPILOT_MODEL; допустимо: " + ", ".join(ALL_MODELS), file=sys.stderr)
        return EXIT_CONFIG
    try:
        answer = ask(a.prompt, model=model, new_chat=not a.continue_chat,
                     headless=False if a.visible else None, wait_timeout=a.wait_timeout, files=a.file)
    except ModelUnavailable as error:
        if error.auto_only:
            print(AUTO_ONLY_MARKER, file=sys.stderr)
            print("В меню Copilot доступен только Auto. Запрос не отправлен.", file=sys.stderr)
            return EXIT_MODEL
        print("Запрошенный режим недоступен в меню Copilot. Проверьте AI_TOOLKIT_COPILOT_MODEL.", file=sys.stderr)
        return EXIT_MODEL
    except SelectorObstructed:
        print("Селектор модели Copilot недоступен. Запрос не отправлен.", file=sys.stderr)
        return 2
    except ModelOptionObstructed:
        print("Пункт выбранного режима Copilot перекрыт. Запрос не отправлен.", file=sys.stderr)
        return 2
    except AuthError:
        print("Профиль Copilot требует входа. Запустите copilot_adapter.py --login.", file=sys.stderr)
        return EXIT_AUTH
    except LimitError as e:
        print(f"⚠ Лимит Copilot: {e}", file=sys.stderr)
        return EXIT_LIMIT
    except RuntimeError as e:
        print(f"⚠ {e}", file=sys.stderr)
        return 2

    if not answer:
        print("⚠ Не нашёл ответ Copilot на странице (селекторы могли устареть).", file=sys.stderr)
        return 1

    print(answer)
    if a.out:
        Path(a.out).write_text(answer, encoding="utf-8")
        print(f"\n✅ Сохранено: {a.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
