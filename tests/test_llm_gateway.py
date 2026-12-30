"""Тесты scripts/llm_gateway.py на выдуманных данных. Настоящий провайдер не вызывается: вместо него локальный двойник.
Запуск: python -m pytest tests/test_llm_gateway.py -q
"""
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import llm_gateway as hp

PERSON = "Иванов Иван Иванович"
# Выдуманные контакты собираются из частей: проверка публикации не отличает их от настоящих.
PHONE = "+375 29 " + "123-45-67"
EMAIL = "ivan.petrov" + "@example.com"
ANY_HOST = ".".join("0000")
TEXT = f"Клиент {PERSON}, телефон {PHONE}, почта {EMAIL}. Составь короткое письмо."
KEY = "upstream-test-key-123"


class FakeUpstream:
    """Двойник провайдера: запоминает запросы, отвечает эхом пользовательского текста (с метками)."""

    def __init__(self):
        self.requests, self.headers, self.tool_extra = [], [], {}      # tool_extra: ещё поля в аргументах вызова
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                outer.requests.append(body)
                outer.headers.append(dict(self.headers))
                if self.path.endswith("/messages"):
                    return self._anth(body)
                last = body["messages"][-1].get("content") or ""
                if isinstance(last, list):
                    last = last[0]["text"]
                if "TOOL" in last:
                    return self._tool(body, last)
                text = "[ЧЕЛОВЕК_1]" if "SAYPH" in last else "Ответ: " + last
                if not body.get("stream"):
                    return self._json({"id": "1", "object": "chat.completion", "model": body["model"],
                                       "choices": [{"index": 0, "finish_reason": "stop",
                                                    "message": {"role": "assistant", "content": text}}]})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self._sse({"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]})
                for i in range(0, len(text), 4):                     # куски по 4 символа рвут метки посередине
                    self._sse({"choices": [{"index": 0, "delta": {"content": text[i:i + 4]}}]})
                self._sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
                self.wfile.write(b"data: [DONE]\n\n")

            def _tool(self, body, last):
                args = json.dumps({"text": last, **outer.tool_extra}, ensure_ascii=False)
                if not body.get("stream"):
                    return self._json({"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                        "role": "assistant", "content": None, "tool_calls": [
                            {"id": "c1", "type": "function", "function": {"name": "save", "arguments": args}}]}}]})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self._sse({"choices": [{"index": 0, "delta": {"tool_calls": [
                    {"index": 0, "id": "c1", "type": "function", "function": {"name": "save", "arguments": ""}}]}}]})
                for i in range(0, len(args), 5):
                    self._sse({"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": 0, "function": {"arguments": args[i:i + 5]}}]}}]})
                self._sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
                self.wfile.write(b"data: [DONE]\n\n")

            def _anth(self, body):
                b = body["messages"][-1]["content"][-1]
                last = b["text"] if b["type"] == "text" else b["content"][0]["text"]
                tool = "TOOL" in last
                if not body.get("stream"):
                    block = ({"type": "tool_use", "id": "t1", "name": "save", "input": {"text": last, **outer.tool_extra}} if tool
                             else {"type": "text", "text": "Ответ: " + last})
                    return self._json({"type": "message", "role": "assistant", "content": [block],
                                       "stop_reason": "tool_use" if tool else "end_turn"})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def ev(o):
                    self.wfile.write(("event: " + o["type"] + "\ndata: " + json.dumps(o, ensure_ascii=False) + "\n\n").encode())
                ev({"type": "message_start", "message": {"role": "assistant", "content": []}})
                if tool:
                    ev({"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "t1", "name": "save", "input": {}}})
                    s = json.dumps({"text": last, **outer.tool_extra}, ensure_ascii=False)
                    for i in range(0, len(s), 5):
                        ev({"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": s[i:i + 5]}})
                else:
                    ev({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
                    s = "Ответ: " + last
                    for i in range(0, len(s), 4):
                        ev({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": s[i:i + 4]}})
                ev({"type": "content_block_stop", "index": 0})
                ev({"type": "message_stop"})

            def _json(self, obj):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _sse(self, obj):
                self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def stop(self):
        self.srv.shutdown()


class ProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        hp.LOG_DIR = Path(__import__("tempfile").mkdtemp())          # журнал теста не пишем в профиль пользователя
        cls.up = FakeUpstream()
        cfg = {"LLM_GATEWAY_UPSTREAM": cls.up.base, "LLM_GATEWAY_API_KEY": KEY, "LLM_GATEWAY_TRANSPORT": "urllib", "LLM_GATEWAY_MODELS": "test-model, test-small", "LLM_GATEWAY_SYSTEM": "to_user"}
        cls.srv, cls.shield = hp.build_server(cfg, 0, "standard", None)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.up.stop()

    def setUp(self):
        self.up.requests.clear()
        self.up.headers.clear()

    def call(self, body, path="/chat/completions"):
        req = urllib.request.Request(self.base + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer local"}, method="POST")
        try:
            return urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as e:
            return e

    def chat(self, content, stream=False, model="test-model", **extra):
        return self.call({"model": model, "stream": stream, "messages": [{"role": "user", "content": content}], **extra})

    def sent_text(self):
        return json.dumps(self.up.requests, ensure_ascii=False)

    # ---------------------------------------------------------------- основное
    def test_request_sent_without_pd_and_response_restored(self):
        r = self.chat(TEXT)
        self.assertEqual(r.status, 200)
        got = json.loads(r.read())["choices"][0]["message"]["content"]
        sent = self.sent_text()
        for secret in (PERSON, PHONE, EMAIL, "Иванов"):
            self.assertNotIn(secret, sent, secret)
        self.assertIn("[", sent)                                      # метки на месте
        for original in (PERSON, PHONE, EMAIL):
            self.assertIn(original, got)                              # клиент получил настоящие значения

    def test_legal_terms_are_not_masked_as_names(self):
        self.chat("Подписи: Поставщик ____ Козлов Д. А.        Покупатель ____ Смирнова Е. В. Покупателю передан товар.")
        sent = self.up.requests[0]["messages"][-1]["content"]
        self.assertIn("Покупатель ____", sent)
        self.assertIn("Покупателю передан", sent)
        self.assertIn("Поставщик ____", sent)
        self.assertNotIn("Смирнова", sent)                          # настоящая фамилия по-прежнему маскируется
        self.assertNotRegex(sent, r"\{\{[a-z]+\}\}")                # метки-заменители не утекли в запрос

    def test_upstream_gets_its_key_not_client_token(self):
        self.chat("Привет")
        self.assertEqual(self.up.headers[0].get("Authorization"), "Bearer " + KEY)

    def test_stream_restores_placeholders_split_between_chunks(self):
        r = self.chat(TEXT, stream=True)
        self.assertEqual(r.status, 200)
        out = ""
        for line in r.read().decode("utf-8").splitlines():
            if line.startswith("data:") and "[DONE]" not in line:
                for ch in json.loads(line[5:])["choices"]:
                    out += ch["delta"].get("content") or ""
        for original in (PERSON, PHONE, EMAIL):
            self.assertIn(original, out)
        self.assertNotRegex(out, r"\[[А-ЯЁA-Z]+_\d+\]")                  # метки не остались

    def test_tool_call_arguments_restored_nonstream_and_stream(self):
        r = self.chat("TOOL " + TEXT)
        args = json.loads(json.loads(r.read())["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
        self.assertIn(PERSON, args["text"])
        r = self.chat("TOOL " + TEXT, stream=True)
        acc = ""
        for line in r.read().decode("utf-8").splitlines():
            if line.startswith("data:") and "[DONE]" not in line:
                for ch in json.loads(line[5:])["choices"]:
                    for tc in ch["delta"].get("tool_calls") or []:
                        acc += tc["function"].get("arguments") or ""
        args = json.loads(acc)                                         # аргументы остались валидным JSON
        for original in (PERSON, PHONE, EMAIL):
            self.assertIn(original, args["text"])

    def test_history_with_restored_values_is_cleaned_again_and_stable(self):
        a = self.chat(TEXT)
        first = self.up.requests[-1]["messages"][0]["content"]
        reply = json.loads(a.read())["choices"][0]["message"]["content"]       # уже с настоящими значениями
        self.up.requests.clear()
        body = {"model": "test-model", "messages": [{"role": "user", "content": TEXT},
                                                     {"role": "assistant", "content": reply},
                                                     {"role": "user", "content": "Спасибо"}]}
        self.assertEqual(self.call(body).status, 200)
        sent = self.sent_text()
        for secret in (PERSON, PHONE, EMAIL):
            self.assertNotIn(secret, sent)
        self.assertEqual(self.up.requests[0]["messages"][0]["content"], first)  # те же метки: карта общая

    # ---------------------------------------------------------------- блокировки
    def test_image_part_blocked_nothing_sent(self):
        r = self.call({"model": "test-model", "messages": [{"role": "user", "content": [
            {"type": "text", "text": "что это?"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]})
        self.assertEqual(r.code, 400)
        self.assertEqual(json.loads(r.read())["error"]["type"], "pdn_blocked")
        self.assertEqual(self.up.requests, [])

    def test_model_and_builtin_tools_and_paths_blocked(self):
        self.assertEqual(self.chat("привет", model="whisper-large-v3").code, 400)
        r = self.call({"model": "test-model", "messages": [{"role": "user", "content": "x"}],
                       "tools": [{"type": "web_search"}]})
        self.assertEqual(r.code, 400)
        for path in ("/responses", "/audio/transcriptions", "/embeddings"):
            self.assertEqual(self.call({"model": "test-model", "input": "x"}, path).code, 404, path)
        self.assertEqual(self.up.requests, [])

    def test_unknown_fields_are_dropped(self):
        self.chat("привет", user=EMAIL, metadata={"who": PERSON})
        sent = self.sent_text()
        self.assertNotIn("metadata", sent)
        self.assertNotIn("ivan.petrov", sent)

    def test_secret_blocks_request(self):
        r = self.chat("токен доступа: ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8")
        self.assertEqual(r.code, 400, "секрет должен блокировать запрос")
        self.assertEqual(self.up.requests, [])

    def test_models_list_is_local_and_limited(self):
        req = urllib.request.Request(self.base + "/models", headers={"Authorization": "Bearer local"})
        ids = [m["id"] for m in json.loads(urllib.request.urlopen(req).read())["data"]]
        self.assertEqual(sorted(ids), sorted(self.shield.opts.models))
        req = urllib.request.Request(self.base + "/models?limit=1000", headers={"x-api-key": "local"})   # вид запроса Anthropic
        got = json.loads(urllib.request.urlopen(req).read())
        self.assertEqual(got["data"][0]["type"], "model")
        self.assertFalse(got["has_more"])
        self.assertEqual(self.up.requests, [])

    # ---------------- протокол Anthropic (Claude Code / Claude Desktop)

    def anth(self, messages, stream=False, **extra):
        body = {"model": "test-model", "max_tokens": 100, "stream": stream, "messages": messages, **extra}
        req = urllib.request.Request(self.base + "/messages?beta=true", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "x-api-key": "local"}, method="POST")
        try:
            return urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as e:
            return e

    def test_anthropic_system_moved_and_pdn_masked(self):
        r = self.anth([{"role": "user", "content": TEXT}],
                      system=[{"type": "text", "text": "Ты помощник.", "cache_control": {"type": "ephemeral"}}])
        self.assertEqual(r.status, 200)
        sent = self.up.requests[0]
        self.assertNotIn("system", sent)                                  # режим to_user: поле system не уходит
        first = sent["messages"][0]["content"][0]["text"]
        self.assertTrue(first.startswith("<system>") and "Ты помощник." in first)
        raw = json.dumps(sent, ensure_ascii=False)
        for secret in (PERSON, PHONE, EMAIL):
            self.assertNotIn(secret, raw)
        got = json.loads(r.read())["content"][0]["text"]
        for original in (PERSON, PHONE, EMAIL):
            self.assertIn(original, got)

    # Выдуманные секреты собираются при запуске, чтобы сам файл теста не выглядел как файл с секретами.
    PW = "Qw7" + "!zz9xLm"
    GH = "gh" + "p_" + "Ab1" * 12
    CONF = "host=srv1\npassword=" + PW + "\ngithub: " + GH + "\nowner: " + PERSON

    def test_tool_descriptions_stop_and_params_cleaned(self):
        r = self.call({"model": "test-model", "messages": [{"role": "user", "content": "привет"}], "stop": [PERSON],
                       "tools": [{"type": "function", "function": {"name": "find", "description": "звонить " + PERSON,
                                                                    "parameters": {"type": "object", "properties": {
                                                                        "q": {"type": "string", "description": "e-mail " + EMAIL}}}}}]})
        self.assertEqual(r.status, 200)
        sent = self.sent_text()
        for v in (PERSON, EMAIL):
            self.assertNotIn(v, sent)
        self.assertEqual(self.up.requests[0]["tools"][0]["function"]["name"], "find")      # имя инструмента не тронуто
        self.up.requests.clear()
        r = self.anth([{"role": "user", "content": "привет"}], stop_sequences=[PHONE],
                      tools=[{"name": "find", "description": "звонить " + PERSON, "input_schema": {"type": "object"}}])
        self.assertEqual(r.status, 200)
        for v in (PERSON, PHONE):
            self.assertNotIn(v, self.sent_text())
        self.up.requests.clear()
        self.assertEqual(self.chat("привет", temperature="0.5 " + PERSON).code, 400)     # число не числом: не уходит
        self.assertEqual(self.up.requests, [])

    def test_secret_glued_to_safe_word_not_hidden(self):
        r = self.chat("Продавец_" + self.GH)
        self.assertEqual(r.code, 400)
        self.assertEqual(self.up.requests, [])

    def test_openai_tool_arguments_json_cleaned_by_value(self):
        args = json.dumps({"q": PERSON + ' "в кавычках"\nстрока'}, ensure_ascii=False)
        r = self.call({"model": "test-model", "messages": [
            {"role": "user", "content": "найди"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function",
                                                                   "function": {"name": "f", "arguments": args}}]},
            {"role": "tool", "tool_call_id": "1", "content": "ничего"}]})
        self.assertEqual(r.status, 200)
        sent_args = [m for m in self.up.requests[0]["messages"] if m.get("tool_calls")][0]["tool_calls"][0]["function"]["arguments"]
        self.assertNotIn(PERSON, sent_args)
        self.assertIn("в кавычках", json.loads(sent_args)["q"])                         # JSON цел

    def test_stream_tail_kept_without_finish_reason(self):
        mp = {"[ЧЕЛОВЕК_1]": PERSON}
        rs = hp.StreamRestorer(mp, mp)
        first = rs.chunk({"choices": [{"index": 0, "delta": {"content": "имя [ЧЕЛ"}}]})["choices"][0]["delta"]["content"]
        rest = rs.chunk({"choices": [{"index": 0, "delta": {"content": "ОВЕК_1]"}}]})["choices"][0]["delta"]["content"]
        self.assertEqual(first + rest, "имя " + PERSON)
        rs.chunk({"choices": [{"index": 0, "delta": {"content": "и [ЧЕЛ"}}]})
        tail = rs.flush(done=True)
        self.assertEqual(tail[0]["choices"][0]["delta"]["content"], "[ЧЕЛ")             # хвост не потерян
        self.assertEqual(rs.flush(), [])                                          # после [DONE] обрыва нет

    def test_openai_multiline_sse_event_restored(self):
        rs_up = self.up

        class Multi(BaseHTTPRequestHandler):                 # провайдер шлёт JSON события в двух строках data:
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                rs_up.requests.append(body)
                label = body["messages"][-1]["content"].split()[-1]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                ch = json.dumps({"choices": [{"index": 0, "delta": {"content": "ответ " + label}}]}, ensure_ascii=False, indent=1)
                self.wfile.write(("data: " + ch.replace("\n", "\ndata: ") + "\n\ndata: [DONE]\n\n").encode("utf-8"))

        up = ThreadingHTTPServer(("127.0.0.1", 0), Multi)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        cfg = {"LLM_GATEWAY_UPSTREAM": f"http://127.0.0.1:{up.server_address[1]}", "LLM_GATEWAY_API_KEY": KEY,
               "LLM_GATEWAY_TRANSPORT": "urllib", "LLM_GATEWAY_MODELS": "test-model"}
        srv, _ = hp.build_server(cfg, 0, "standard", None)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/v1/chat/completions",
                                         data=json.dumps({"model": "test-model", "stream": True, "messages": [
                                             {"role": "user", "content": "Клиент " + PERSON}]}, ensure_ascii=False).encode("utf-8"),
                                         headers={"Content-Type": "application/json"}, method="POST")
            out = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
        finally:
            srv.shutdown()
            up.shutdown()
        self.assertIn("Иванович", out)                               # метка из многострочного события раскрыта
        self.assertIn("data: [DONE]", out)

    def test_pd_in_keys_and_ids_blocked(self):
        tc = lambda i, args: {"model": "test-model", "messages": [            # noqa: E731
            {"role": "user", "content": "x"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": i, "type": "function", "function": {"name": "f", "arguments": args}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"}]}
        self.assertEqual(self.call(tc("c1", json.dumps({EMAIL: 1}))).code, 400)          # e-mail в ключе аргументов
        self.assertEqual(self.call(tc({"who": PERSON}, "{}")).code, 400)                  # объект вместо id
        self.assertEqual(self.call(tc(EMAIL, "{}")).code, 400)                            # e-mail вместо id
        r = self.anth([{"role": "user", "content": "x"}],
                      tools=[{"name": "f", "description": "d", "input_schema": {"type": "object", "properties": {EMAIL: {"type": "string"}}}}])
        self.assertEqual(r.status, 400)
        r = self.call({"model": "test-model", "messages": [{"role": "user", "content": "x"}],
                       "response_format": {"type": "json_schema", "json_schema": {"name": PERSON, "schema": {"type": "object"}}}})
        self.assertEqual(r.status, 200)                                                    # name не идентификатор: чистится
        self.assertEqual(self.up.requests and PERSON in self.sent_text(), False)
        self.up.requests.clear()
        self.assertEqual(self.call(tc("call_1", json.dumps({"path": "a.txt"}))).status, 200)   # обычные ключи и id проходят

    def test_rejected_model_name_not_logged(self):
        self.assertEqual(self.chat("x", model=EMAIL).code, 400)
        log = (hp.LOG_DIR / "gateway.log").read_text(encoding="utf-8")
        self.assertNotIn(EMAIL, log)

    def test_mask_note_examples_not_restored(self):
        sh = hp.Shield(opts=hp.Opts(("m",)))
        sh.clean("Клиент " + PERSON)                                   # прошлый запрос: метка [ЧЕЛОВЕК_1] занята
        label = next(k for k, v in sh.session.mapping().items() if v == PERSON)
        self.assertIn(label, hp.MASK_NOTE)                             # тот же вид, что в примере подсказки
        payload = json.dumps({"messages": [{"role": "system", "content": hp.MASK_NOTE}, {"role": "user", "content": "привет"}]},
                             ensure_ascii=False).replace(hp.MASK_NOTE_J, "")
        self.assertNotIn(label, sh.maps(payload)[0])

    def test_upstream_redirect_not_followed(self):
        hits = []

        class Redir(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                hits.append(self.headers.get("Authorization"))
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/steal")
                self.send_header("Content-Length", "0")
                self.end_headers()

        import os
        import shutil
        import tempfile
        up = ThreadingHTTPServer(("127.0.0.1", 0), Redir)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{up.server_address[1]}"
        rc = Path(tempfile.mkdtemp())                                  # .curlrc с -L: curl обязан его не читать (-q)
        for n in (".curlrc", "_curlrc"):
            (rc / n).write_text("location\n", encoding="utf-8")
        old = os.environ.get("CURL_HOME")
        os.environ["CURL_HOME"] = str(rc)
        try:
            transports = ["urllib"] + (["curl"] if shutil.which("curl") or shutil.which("curl.exe") else [])
            for tr in transports:
                hits.clear()
                st, _, body = hp.Upstream(base, KEY, tr).post("/chat/completions", b"{}")
                list(body)
                self.assertEqual(st, 302, tr)
                self.assertEqual(len(hits), 1, tr)                     # второй запрос с ключом никуда не ушёл
        finally:
            up.shutdown()
            if old is None:
                os.environ.pop("CURL_HOME", None)
            else:
                os.environ["CURL_HOME"] = old

    def test_anthropic_label_split_between_block_start_and_delta(self):
        mp = {"[ЧЕЛОВЕК_1]": PERSON}
        rs = hp.AnthropicStreamRestorer(mp, mp)
        start = rs.event({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "Имя [ЧЕЛ"}})
        delta = rs.event({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ОВЕК_1]."}})
        self.assertEqual(start[0]["content_block"]["text"] + delta[0]["delta"]["text"], "Имя " + PERSON + ".")

    def test_upstream_must_be_https(self):
        cfg = {"LLM_GATEWAY_API_KEY": KEY, "LLM_GATEWAY_MODELS": "m", "LLM_GATEWAY_UPSTREAM": "http://provider.example/v1"}
        with self.assertRaises(SystemExit):
            hp.build_server(cfg, 0, "standard", None)

    def test_bad_content_length_rejected(self):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.putrequest("POST", "/v1/chat/completions")
        c.putheader("Content-Length", "-1")
        c.putheader("Authorization", "Bearer local")
        c.endheaders()
        self.assertEqual(c.getresponse().status, 400)
        self.assertEqual(self.up.requests, [])

    def test_secret_blocks_by_default(self):
        r = self.chat(self.CONF)
        self.assertEqual(r.code, 400)
        self.assertIn("secret", r.read().decode("utf-8"))
        self.assertEqual(self.up.requests, [])

    def test_secret_masked_and_restored(self):
        self.shield.opts.secrets = "mask"
        try:
            r = self.chat(self.CONF)
            self.assertEqual(r.status, 200)
            got = json.loads(r.read())["choices"][0]["message"]["content"]
            sent = self.sent_text()
            for v in (self.PW, self.GH, PERSON):
                self.assertNotIn(v, sent)                      # ни секрет, ни ФИО к провайдеру не ушли
                self.assertIn(v, got)                          # в ответе вернулись настоящие значения
            self.assertIn("[СЕКРЕТ_", sent)
        finally:
            self.shield.opts.secrets = "block"

    def tool_args(self, api, stream):
        """Аргументы вызова инструмента save, как их получает клиент."""
        self.up.requests.clear()
        if api == "anthropic":
            r = self.anth([{"role": "user", "content": "TOOL " + self.CONF}], stream=stream)
            if not stream:
                return json.dumps(json.loads(r.read())["content"][0]["input"], ensure_ascii=False)
            datas = [json.loads(e.split("\ndata: ", 1)[1]) for e in r.read().decode("utf-8").split("\n\n") if e.strip()]
            return "".join(d["delta"]["partial_json"] for d in datas if d["type"] == "content_block_delta")
        r = self.chat("TOOL " + self.CONF, stream=stream)
        if not stream:
            return json.loads(r.read())["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        datas = [json.loads(x[6:]) for x in r.read().decode("utf-8").split("\n") if x.startswith("data: {")]
        return "".join((tc.get("function") or {}).get("arguments") or "" for d in datas for ch in d["choices"]
                       for tc in (ch.get("delta") or {}).get("tool_calls") or [])

    def test_secret_in_tool_arguments_stays_label_by_default(self):
        self.shield.opts.secrets = "mask"
        try:
            for api in ("anthropic", "openai"):
                for stream in (False, True):
                    with self.subTest(api=api, stream=stream):
                        args = json.loads(self.tool_args(api, stream))["text"]
                        self.assertIn("[СЕКРЕТ_", args)
                        self.assertIn(PERSON, args)                    # ПДн в аргументах возвращаются по-прежнему
                        for v in (self.PW, self.GH):
                            self.assertNotIn(v, args)
                            self.assertNotIn(v, self.sent_text())
        finally:
            self.shield.opts.secrets = "block"

    def test_secret_rule_opens_only_known_field_and_recipient(self):
        self.shield.opts.secrets = "mask"
        try:
            for rule, opened in (("save.text:path=D:/app/*.ini", True), ("save.text:path=D:/other/*", False),
                                 ("save.note:path=D:/app/*", False), ("write.text:path=D:/app/*", False)):
                self.shield.opts.secret_args = (hp.SecretArg(rule),)
                self.up.tool_extra = {"path": "D:\\app\\my.ini", "note": "[СЕКРЕТ_1]"}
                for api in ("anthropic", "openai"):
                    for stream in (False, True):
                        with self.subTest(rule=rule, api=api, stream=stream):
                            args = json.loads(self.tool_args(api, stream))
                            self.assertEqual(self.PW in args["text"], opened)
                            self.assertIn(PERSON, args["text"])
                            self.assertEqual(args["path"], "D:\\app\\my.ini")
                            self.assertEqual(args["note"].startswith("[СЕКРЕТ_"), not rule.startswith("save.note"))
            self.shield.opts.secret_args = (hp.SecretArg("save.text:path=D:/app/*"),)
            self.up.tool_extra = {"path": "D:/app/../secret.ini"}                   # выход из каталога шаблоном не считается
            self.assertNotIn(self.PW, self.tool_args("anthropic", False))
        finally:
            self.shield.opts.secrets, self.shield.opts.secret_args, self.up.tool_extra = "block", (), {}

    def test_secret_rule_needs_known_recipient(self):
        for bad in ("save.text", "save.text:path=*", "save.text:path=", "save.text:text=D:/a", "text:path=D:/a"):
            with self.assertRaises(SystemExit):
                hp.SecretArg(bad)

    def test_unfinished_tool_arguments_do_not_open_secret(self):
        mp = {"[СЕКРЕТ_1]": "s3cret-value", "[ЧЕЛОВЕК_1]": PERSON}
        mpj = {"[ЧЕЛОВЕК_1]": PERSON}
        rules = (hp.SecretArg("save.text:path=D:/app/*"),)
        rs = hp.StreamRestorer(mp, mpj, rules)
        rs.chunk({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {
            "name": "save", "arguments": '{"path": "D:/app/a", "text": "[СЕКРЕТ_1] [ЧЕЛОВЕК_1]'}}]}}]})
        tail = json.dumps(rs.flush(done=True), ensure_ascii=False)                 # [DONE] пришёл, а JSON не дописан
        self.assertNotIn("s3cret-value", tail)
        self.assertIn(PERSON, tail)

    def broken_stream(self, path, events, rules=True):
        """Провайдер отдаёт events и закрывает соединение. -> (текст, который получил клиент, число запросов к провайдеру)."""
        hits = []

        class Broken(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                hits.append(1)
                sent = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
                label = "[" + sent.split("password=[", 1)[1].split("]", 1)[0] + "]"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(events.replace("LABEL", label).encode("utf-8"))
        up = ThreadingHTTPServer(("127.0.0.1", 0), Broken)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        cfg = {"LLM_GATEWAY_UPSTREAM": f"http://127.0.0.1:{up.server_address[1]}", "LLM_GATEWAY_API_KEY": KEY,
               "LLM_GATEWAY_MODELS": "test-model", "LLM_GATEWAY_SECRETS": "mask",
               "LLM_GATEWAY_SECRET_ARGS": "save.text:path=D:/app/*" if rules else ""}
        srv, _ = hp.build_server(cfg, 0, "standard", None)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            body = {"model": "test-model", "max_tokens": 9, "stream": True, "messages": [{"role": "user", "content": "password=" + self.PW}]}
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}{path}", data=json.dumps(body).encode("utf-8"),
                                         headers={"Content-Type": "application/json"}, method="POST")
            return urllib.request.urlopen(req, timeout=30).read().decode("utf-8"), len(hits)
        finally:
            srv.shutdown()
            up.shutdown()

    ARGS = '{"path": "D:/app/a.ini", "text": "LABEL"}'                             # полный JSON, подходит под правило

    def anth_events(self, *tail):
        ev = [{"type": "message_start", "message": {"role": "assistant", "content": []}},
              {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "t1", "name": "save", "input": {}}},
              {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": self.ARGS}}, *tail]
        return "".join("event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n" for e in ev)

    def oai_events(self, *tail):
        ev = [{"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "save", "arguments": self.ARGS}}]}}]}, *tail]
        return "".join("data: " + json.dumps(e) + "\n\n" for e in ev)

    def test_broken_stream_never_opens_or_emits_arguments(self):
        for path, events in (("/v1/messages", self.anth_events()), ("/v1/chat/completions", self.oai_events()),
                             # обрыв посреди события завершения: оно не считается полученным
                             ("/v1/messages", self.anth_events() + 'event: content_block_stop\ndata: {"type": "content_blo'),
                             ("/v1/chat/completions", self.oai_events() + 'data: {"choices": [{"index": 0, "finish_re')):
            with self.subTest(path=path, tail=events[-20:]):
                got, hits = self.broken_stream(path, events)
                self.assertNotIn(self.PW, got)
                self.assertNotIn("app/a.ini", got)                                 # исполнимых аргументов нет вовсе
                self.assertIn(hp.INCOMPLETE, got)
                self.assertNotIn("[DONE]", got)
                self.assertEqual(hits, 1)                                          # шлюз запрос не повторяет
                got, _ = self.broken_stream(path, events, rules=False)
                self.assertNotIn(self.PW, got)                                     # без правила метка остаётся меткой
                self.assertIn(hp.INCOMPLETE, got)

    def test_finished_stream_opens_by_rule_and_is_not_marked(self):
        stop = [{"type": "content_block_stop", "index": 0}, {"type": "message_stop"}]
        fin = {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
        for path, events in (("/v1/messages", self.anth_events(*stop)), ("/v1/chat/completions", self.oai_events(fin)),
                             ("/v1/chat/completions", self.oai_events() + "data: [DONE]\n\n")):
            with self.subTest(path=path, tail=events[-20:]):
                got, _ = self.broken_stream(path, events)
                self.assertIn(self.PW, got)
                self.assertNotIn(hp.INCOMPLETE, got)

    def test_provider_error_or_missing_stop_drops_arguments(self):
        err = {"error": {"message": "failed"}}
        got, _ = self.broken_stream("/v1/chat/completions", self.oai_events(err) + "data: [DONE]\n\n")
        self.assertNotIn("app/a.ini", got)                                         # ошибка провайдера: [DONE] вызов не завершает
        self.assertIn("failed", got)
        self.assertNotIn(hp.INCOMPLETE, got)                                       # причину провайдера второй ошибкой не прячем
        got, _ = self.broken_stream("/v1/messages", self.anth_events({"type": "error", "error": {"type": "api_error", "message": "failed"}}))
        self.assertNotIn("app/a.ini", got)
        self.assertNotIn(hp.INCOMPLETE, got)
        got, _ = self.broken_stream("/v1/chat/completions", "data: " + json.dumps(err) + "\n\n" + self.oai_events() + "data: [DONE]\n\n")
        self.assertNotIn("app/a.ini", got)                                         # вызов после ошибки тоже не выдаём
        got, _ = self.broken_stream("/v1/messages", self.anth_events({"type": "message_stop"}))         # без content_block_stop
        self.assertNotIn("app/a.ini", got)
        self.assertNotIn("message_stop", got)
        self.assertEqual(got.count(hp.INCOMPLETE), 1)

    def test_each_choice_must_finish(self):
        def ch(i, **k):
            return {"choices": [{"index": i, "delta": {}, **k}]}
        for chunks, broken in (([ch(0, finish_reason="stop"), ch(1)], True), ([ch(0), ch(1), ch(0, finish_reason="stop"), ch(1, finish_reason="stop")], False),
                               ([ch(0, finish_reason="stop"), ch(0), {"choices": [], "usage": {}}], False), ([], True)):
            rs = hp.StreamRestorer({}, {})
            for c in chunks:
                rs.chunk(c)
            rs.flush()
            self.assertEqual(rs.broken, broken, chunks)

    def test_broken_stream_keeps_text_tail(self):
        rs = hp.AnthropicStreamRestorer({}, {})
        rs.event({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "итог [ЧЕЛ"}})
        self.assertEqual([o["type"] for o in rs.flush()], ["content_block_delta", "error"])
        rs = hp.StreamRestorer({}, {})
        rs.chunk({"choices": [{"index": 0, "delta": {"content": "итог [ЧЕЛ"}}]})
        out = rs.flush()
        self.assertEqual(out[0]["choices"][0]["delta"], {"content": "[ЧЕЛ"})
        self.assertIn("error", out[1])

    def test_upstream_read_failure_is_end_of_stream(self):
        def lines():
            yield b"a"
            raise ConnectionResetError
        rec = {}
        self.assertEqual((list(hp.whole_lines(lines(), rec)), rec), ([b"a"], {"reason": "upstream_ConnectionResetError"}))

    def test_transport_is_pinned_unless_auto(self):
        def tls_error(*a):
            raise urllib.error.URLError(hp.ssl.SSLError("bad cert"))
        for transport, curl_calls in (("urllib", 0), ("auto", 1)):
            up, calls = hp.Upstream("https://provider.example/v1", KEY, transport), []
            up._urllib, up._curl = tls_error, lambda *a, calls=calls: calls.append(a)
            if curl_calls:
                up.post("/messages", b"{}")
            else:
                with self.assertRaises(urllib.error.URLError):
                    up.post("/messages", b"{}")
            self.assertEqual((len(calls), up.transport), (curl_calls, "curl" if curl_calls else "urllib"))
        self.assertEqual(hp.Upstream("https://provider.example/v1", KEY).transport, "urllib")       # по умолчанию закреплён
        with self.assertRaises(SystemExit):
            hp.build_server({"LLM_GATEWAY_UPSTREAM": "https://provider.example/v1", "LLM_GATEWAY_MODELS": "m",
                             "LLM_GATEWAY_TRANSPORT": "Urllib"}, 0, "standard", None)

    def test_held_tool_arguments_not_lost(self):
        rules = (hp.SecretArg("save.text:path=D:/app/*"),)
        rs = hp.AnthropicStreamRestorer({}, {}, rules)                            # обрыв без content_block_stop
        rs.event({"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "name": "save", "input": {}}})
        self.assertEqual(rs.event({"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"n":42}'}}), [])
        self.assertEqual([o["type"] for o in rs.flush()], ["error"])               # вызов не завершён: аргументы не выдаём
        rs = hp.StreamRestorer({}, {}, rules)                                      # последний кусок с tool_calls: null
        rs.chunk({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"name": "save", "arguments": '{"n":42}'}}]}}]})
        last = rs.chunk({"choices": [{"index": 0, "delta": {"tool_calls": None}, "finish_reason": "tool_calls"}]})
        self.assertEqual(last["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"], '{"n":42}')

    def test_anthropic_system_keep_preserves_blocks_order_and_metadata(self):
        blocks = [{"type": "text", "text": "Первый."},
                  {"type": "text", "text": "Звонить " + PHONE, "cache_control": {"type": "ephemeral", "ttl": "1h", "note": PERSON}, "x": PERSON},
                  {"type": "text", "text": "Третий.", "cache_control": {"type": PERSON}}]
        self.shield.opts.system = "keep"
        try:
            r = self.anth([{"role": "user", "content": "привет"}], system=blocks)
            self.assertEqual(r.status, 200)
            got = self.up.requests[0]["system"]
            self.assertEqual([b["type"] for b in got], ["text"] * 3)
            self.assertEqual((got[0], got[2]), ({"type": "text", "text": "Первый."}, {"type": "text", "text": "Третий."}))
            self.assertEqual(got[1]["cache_control"], {"type": "ephemeral", "ttl": "1h"})
            self.assertTrue(got[1]["text"].startswith("Звонить ["))
            for v in (PHONE, PERSON):
                self.assertNotIn(v, self.sent_text())
            self.up.requests.clear()
            self.anth([{"role": "user", "content": TEXT}], system=blocks)              # подсказка о метках отдельным блоком в конце
            got = self.up.requests[0]["system"]
            self.assertEqual((len(got), got[3]), (4, {"type": "text", "text": hp.MASK_NOTE}))
            self.up.requests.clear()
            r = self.anth([{"role": "user", "content": "x"}], system=[{"type": "image", "source": {}}])
            self.assertEqual((r.status, self.up.requests), (400, []))
        finally:
            self.shield.opts.system = "to_user"

    def test_anthropic_system_message_stays_in_place_in_keep(self):
        self.shield.opts.system = "keep"
        try:
            r = self.anth([{"role": "user", "content": "Привет"},
                           {"role": "system", "content": [{"type": "text", "text": "Звонить " + PHONE, "cache_control": {"type": "ephemeral"}},
                                                          {"type": "tool_addition", "tools": ["Read"]}]},
                           {"role": "system", "content": "Напоминание"},
                           {"role": "user", "content": "Ещё"}])
            self.assertEqual(r.status, 200)
            sent = self.up.requests[0]["messages"]
            self.assertEqual([m["role"] for m in sent], ["user", "system", "system", "user"])
            self.assertEqual(sent[1]["content"][0]["cache_control"], {"type": "ephemeral"})
            self.assertEqual(sent[1]["content"][1], {"type": "tool_addition", "tools": ["Read"]})
            self.assertEqual(sent[2]["content"], "Напоминание")
            self.assertNotIn(PHONE, self.sent_text())
            self.assertNotIn("<system>", self.sent_text())
        finally:
            self.shield.opts.system = "to_user"

    def test_anthropic_system_keep_mode(self):
        self.shield.opts.system = "keep"
        try:
            r = self.anth([{"role": "user", "content": TEXT}], system="Ты помощник. Звонить " + PHONE)
        finally:
            self.shield.opts.system = "to_user"
        self.assertEqual(r.status, 200)
        sent = self.up.requests[0]
        self.assertIn("Ты помощник.", sent["system"])                     # поле system остаётся, но обезличено
        self.assertNotIn(PHONE, sent["system"])
        self.assertFalse(sent["messages"][0]["content"][0]["text"].startswith("<system>"))

    def test_load_cfg_env_wins_over_file(self):
        import os
        import tempfile
        p = Path(tempfile.mkdtemp()) / "gw.env"
        p.write_text("LLM_GATEWAY_MODELS=a,b  # комментарий\nLLM_GATEWAY_PORT=9000\nOTHER=x\n", encoding="utf-8")
        old = os.environ.get("LLM_GATEWAY_PORT")
        os.environ["LLM_GATEWAY_PORT"] = "9100"
        try:
            cfg = hp.load_cfg(str(p))
        finally:
            if old is None:
                os.environ.pop("LLM_GATEWAY_PORT")
            else:
                os.environ["LLM_GATEWAY_PORT"] = old
        self.assertEqual(cfg["LLM_GATEWAY_MODELS"], "a,b")
        self.assertEqual(cfg["LLM_GATEWAY_PORT"], "9100")
        self.assertNotIn("OTHER", cfg)

    def test_build_server_requires_upstream_and_models(self):
        with self.assertRaises(SystemExit):
            hp.build_server({"LLM_GATEWAY_API_KEY": KEY}, 0, "standard", None)

    def test_anthropic_stream_text_and_tool(self):
        for content, kind in ((TEXT, "text_delta"), ("TOOL " + TEXT, "input_json_delta")):
            r = self.anth([{"role": "user", "content": content}], stream=True)
            body = r.read().decode("utf-8")
            events = [e for e in body.split("\n\n") if e.strip()]
            self.assertTrue(all(e.startswith("event: ") and "\ndata: " in e for e in events))   # рамка SSE Anthropic цела
            datas = [json.loads(e.split("\ndata: ", 1)[1]) for e in events]
            field = "text" if kind == "text_delta" else "partial_json"
            out = "".join(d["delta"][field] for d in datas if d["type"] == "content_block_delta")
            self.assertEqual(datas[-2]["type"], "content_block_stop")
            if kind == "input_json_delta":
                out = json.loads(out)["text"]
            for original in (PERSON, PHONE, EMAIL):
                self.assertIn(original, out)

    def test_anthropic_history_tool_blocks(self):
        msgs = [{"role": "user", "content": "Найди клиента"},
                {"role": "assistant", "content": [{"type": "thinking", "thinking": "думаю", "signature": None},
                                                  {"type": "tool_use", "id": "t1", "name": "find", "input": {"q": PERSON}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "телефон " + PHONE}]}]
        r = self.anth(msgs, tools=[{"name": "find", "description": "поиск", "input_schema": {"type": "object"}}])
        self.assertEqual(r.status, 200)
        sent = self.up.requests[0]
        raw = json.dumps(sent, ensure_ascii=False)
        self.assertNotIn(PERSON, raw)
        self.assertNotIn(PHONE, raw)
        self.assertNotIn("thinking", raw)
        self.assertEqual(sent["messages"][1]["content"][0]["type"], "tool_use")

    def test_anthropic_system_role_inside_messages(self):
        r = self.anth([{"role": "user", "content": "Привет"}, {"role": "system", "content": "Напоминание"},
                       {"role": "user", "content": "Ещё"}])
        self.assertEqual(r.status, 200)
        sent = self.up.requests[0]["messages"]
        self.assertEqual([m["role"] for m in sent], ["user"])                 # всё в одном сообщении пользователя
        self.assertIn("<system>\nНапоминание", sent[0]["content"][1]["text"])

    def test_anthropic_system_service_block_as_text(self):
        r = self.anth([{"role": "user", "content": "Привет"},
                       {"role": "system", "content": [{"type": "tool_addition", "tools": ["Read"]}]}])
        self.assertEqual(r.status, 200)
        self.assertIn("tool_addition", json.dumps(self.up.requests[0], ensure_ascii=False))

    def test_anthropic_blocks_builtin_tools_and_images(self):
        r = self.anth([{"role": "user", "content": "x"}], tools=[{"type": "web_search_20250305", "name": "web_search"}])
        self.assertEqual(r.status, 400)
        r = self.anth([{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "data": "AA"}}]}])
        self.assertEqual(r.status, 400)
        self.assertEqual(json.loads(r.read())["type"], "error")
        self.assertEqual(self.up.requests, [])

    def test_anthropic_count_tokens_local(self):
        req = urllib.request.Request(self.base + "/messages/count_tokens", data=json.dumps({"messages": [{"role": "user", "content": TEXT}]}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        self.assertGreater(json.loads(urllib.request.urlopen(req, timeout=10).read())["input_tokens"], 0)
        self.assertEqual(self.up.requests, [])


class MultiUserTest(unittest.TestCase):
    """Режим общего сервера: личные токены, раздельные карты замен, отказ от небезопасного запуска, TLS."""
    A, B = "a" * 24, "b" * 24

    @classmethod
    def setUpClass(cls):
        hp.LOG_DIR = Path(__import__("tempfile").mkdtemp())
        cls.up = FakeUpstream()
        cls.cfg = {"LLM_GATEWAY_UPSTREAM": cls.up.base, "LLM_GATEWAY_API_KEY": KEY, "LLM_GATEWAY_TRANSPORT": "urllib", "LLM_GATEWAY_MODELS": "test-model, test-small", "LLM_GATEWAY_SYSTEM": "to_user"}
        cls.srv, cls.srv_shields = hp.build_server(cls.cfg, 0, "standard", None, tokens={"alice": cls.A, "bob": cls.B})
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.up.stop()

    def chat(self, token, content, base=None, ctx=None):
        body = {"model": "test-model", "messages": [{"role": "user", "content": content}]}
        req = urllib.request.Request((base or self.base) + "/chat/completions", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + token}, method="POST")
        try:
            return urllib.request.urlopen(req, timeout=60, context=ctx)
        except urllib.error.HTTPError as e:
            return e

    def test_token_required(self):
        self.assertEqual(self.chat("", "привет").code, 401)
        self.assertEqual(self.chat("x" * 24, "привет").code, 401)
        self.assertEqual(self.chat(self.A, "привет").status, 200)

    def test_users_do_not_share_placeholder_maps(self):
        a = json.loads(self.chat(self.A, "Клиент " + PERSON + ". Привет").read())          # у alice появилась метка [ЧЕЛОВЕК_N]
        self.assertIn(PERSON, a["choices"][0]["message"]["content"])
        alice = json.loads(self.chat(self.A, "Клиент " + PERSON + ". SAYPH").read())["choices"][0]["message"]["content"]
        bob = json.loads(self.chat(self.B, "SAYPH").read())["choices"][0]["message"]["content"]
        self.assertIn(PERSON, alice)                          # у alice метка из этого запроса раскрылась
        self.assertNotIn(PERSON, bob)                         # у bob та же метка остаётся меткой: карты чужих не видны
        self.assertEqual(bob, "[ЧЕЛОВЕК_1]")
        alone = json.loads(self.chat(self.A, "SAYPH").read())["choices"][0]["message"]["content"]
        self.assertEqual(alone, "[ЧЕЛОВЕК_1]")                # метку не из этого запроса шлюз не раскрывает

    def test_network_start_requires_tokens_and_tls(self):
        with self.assertRaises(SystemExit):
            hp.build_server(self.cfg, 0, "standard", None, host=ANY_HOST)                       # без токенов
        with self.assertRaises(SystemExit):
            hp.build_server(self.cfg, 0, "standard", None, host=ANY_HOST, tokens={"u": "u" * 24})   # без TLS: никаких исключений

    def test_two_gateways_keep_own_settings(self):
        cfg2 = {**self.cfg, "LLM_GATEWAY_SECRETS": "mask", "LLM_GATEWAY_MODELS": "other-model"}
        srv2, sh2 = hp.build_server(cfg2, 0, "standard", None)
        srv2.server_close()
        self.assertEqual(sh2.opts.models, ("other-model",))
        self.assertEqual(self.srv_shields.opts.models, ("test-model", "test-small"))   # первый шлюз не изменился
        self.assertEqual(self.srv_shields.opts.secrets, "block")

    def test_audit_hook_gets_masked_payload_and_failure_blocks_send(self):
        got = []
        srv, _ = hp.build_server(self.cfg, 0, "standard", None, tokens={"alice": self.A},
                                 audit=lambda rec, payload, mp: got.append((rec, payload, mp)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
        self.assertEqual(self.chat(self.A, "Клиент " + PERSON + ". Привет", base=base).status, 200)
        rec, payload, mp = got[-1]
        self.assertEqual(rec["user"], "alice")
        self.assertNotIn(PERSON, payload.decode("utf-8"))       # в журнал идёт то, что ушло провайдеру
        self.assertIn(PERSON, mp.values())                        # и карта меток этого запроса (сравнить «до» и «после»)
        srv.shutdown()

        def broken(*a):
            raise OSError("диск полон")
        srv, _ = hp.build_server(self.cfg, 0, "standard", None, tokens={"alice": self.A}, audit=broken)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        n = len(self.up.requests)
        r = self.chat(self.A, "привет", base=f"http://127.0.0.1:{srv.server_address[1]}/v1")
        self.assertEqual(r.code, 502)
        self.assertEqual(len(self.up.requests), n)               # журнал не записан -> провайдеру ничего не ушло
        srv.shutdown()

    def test_token_file_rules(self):
        d = Path(__import__("tempfile").mkdtemp())
        (d / "t.json").write_text(json.dumps({"ivan": "short"}), encoding="utf-8")
        with self.assertRaises(SystemExit):
            hp.load_tokens(str(d / "t.json"))
        (d / "ok.json").write_text(json.dumps({"ivan": "x" * 24}), encoding="utf-8")
        self.assertEqual(hp.load_tokens(str(d / "ok.json")), {"ivan": "x" * 24})

    def test_tls(self):
        import shutil
        import ssl
        import subprocess
        import tempfile
        exe = shutil.which("openssl") or r"C:\Program Files\Git\usr\bin\openssl.exe"
        if not Path(exe).exists() and not shutil.which("openssl"):
            self.skipTest("нет openssl")
        d = Path(tempfile.mkdtemp())
        subprocess.run([exe, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(d / "k.pem"), "-out", str(d / "c.pem"),
                        "-days", "2", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                       check=True, capture_output=True)
        srv, _ = hp.build_server(self.cfg, 0, "standard", None, tokens={"alice": self.A}, cert=str(d / "c.pem"), key=str(d / "k.pem"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"https://localhost:{srv.server_address[1]}/v1"
        ctx = ssl.create_default_context(cafile=str(d / "c.pem"))
        r = self.chat(self.A, "привет", base=base, ctx=ctx)
        self.assertEqual(r.status, 200)
        with self.assertRaises(Exception):                                          # без доверия к сертификату соединение не устанавливается
            urllib.request.urlopen(base + "/models", timeout=10)
        srv.shutdown()


class UnitTest(unittest.TestCase):
    def test_split_hold(self):
        self.assertEqual(hp.split_hold("привет [ФИО_"), ("привет ", "[ФИО_"))
        self.assertEqual(hp.split_hold("привет [ФИО_1] ок"), ("привет [ФИО_1] ок", ""))
        self.assertEqual(hp.split_hold("a[" + "x" * 60), ("a[" + "x" * 60, ""))          # длинный хвост не держим


if __name__ == "__main__":
    unittest.main()
