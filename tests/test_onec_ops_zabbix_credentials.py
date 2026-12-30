"""Токен Zabbix: уходит только настроенному сервису и не попадает в ошибки. Данные синтетические, сети нет."""
import importlib
import io
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
m = importlib.import_module("onec_ops_mcp")

SAMPLE = "synthetic-0001"
HOME = "http://zbx.example/api_jsonrpc.php"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("ZABBIX_URL", HOME)
    monkeypatch.setenv("ZABBIX_TOKEN", SAMPLE)


def test_env_token_goes_only_to_configured_service():
    assert m.zabbix_credentials() == (HOME, SAMPLE)
    for same in ("http://ZBX.example:80/zabbix/api_jsonrpc.php", "http://zbx.example"):
        assert m.zabbix_credentials(same) == (same, SAMPLE)
    for other in ("http://other.example/api_jsonrpc.php", "https://zbx.example/", "http://zbx.example:8080/",
                  "http://zbx.example.other.example/", "http://zbx.example" + "@other.example/", "http://[кривой"):
        with pytest.raises(RuntimeError, match="не отправляю") as e:
            m.zabbix_credentials(other)
        assert SAMPLE not in str(e.value)
        assert m.zabbix_credentials(other, "свой") == (other, "свой")


def test_preset_url_is_configured_service(monkeypatch):
    monkeypatch.delenv("ZABBIX_URL")
    assert m.zabbix_credentials(preset_url=HOME) == (HOME, SAMPLE)
    with pytest.raises(RuntimeError, match="не отправляю"):
        m.zabbix_credentials("http://other.example/", preset_url=HOME)
    with pytest.raises(RuntimeError, match="не отправляю"):      # сервис вообще не настроен
        m.zabbix_credentials("http://other.example/")
    monkeypatch.delenv("ZABBIX_TOKEN")
    assert m.zabbix_credentials("http://other.example/") == ("http://other.example/", "")

def test_preset_does_not_authorize_sending_token_of_configured_url():
    other = "http://preset.example/"
    assert m.zabbix_credentials(preset_url=other) == (HOME, SAMPLE)
    with pytest.raises(RuntimeError, match="не отправляю"):
        m.zabbix_credentials(other, preset_url=other)
    assert m.zabbix_credentials(other, "explicit-sample", preset_url=other) == (other, "explicit-sample")

def test_explicit_origin_port_cannot_match_default_port():
    with pytest.raises(RuntimeError, match="не отправляю"):
        m.zabbix_credentials("http://zbx.example:0/")

def test_dotenv_url_does_not_bind_existing_environment_token(tmp_path, monkeypatch):
    file_url = "http://file.example/"
    (tmp_path / ".env").write_text(f"ZABBIX_URL={file_url}\n", encoding="utf-8")
    monkeypatch.delenv("ZABBIX_URL")
    added = m.load_launch_env(str(tmp_path))
    assert "ZABBIX_URL" not in added and "ZABBIX_URL" not in os.environ
    with pytest.raises(RuntimeError, match="не отправляю"):
        m.zabbix_credentials(file_url)
    assert m.zabbix_credentials(preset_url=HOME) == (HOME, SAMPLE)

@pytest.mark.parametrize("configured_url", ["", HOME])
def test_dotenv_does_not_pair_token_and_url_from_different_files(tmp_path, monkeypatch, configured_url):
    a, b = tmp_path / "first", tmp_path / "second"
    a.mkdir()
    b.mkdir()
    (a / ".env").write_text(f"ZABBIX_URL={HOME}\n", encoding="utf-8")
    (b / ".env").write_text(f"ZABBIX_TOKEN={SAMPLE}\n", encoding="utf-8")
    monkeypatch.setenv("ZABBIX_URL", configured_url)
    monkeypatch.setenv("ZABBIX_TOKEN", "")
    added = m.load_launch_env(str(a), str(b))
    assert os.environ["ZABBIX_URL"] == HOME
    assert "ZABBIX_TOKEN" not in os.environ and "ZABBIX_TOKEN" not in added

def test_json_rpc_error_keeps_code_not_server_supplied_text():
    def rejected(url, payload, headers):
        return {"jsonrpc": "2.0", "id": 1, "error": {
            "code": -32602, "message": "Invalid params", "data": "synthetic restricted diagnostic"}}

    with pytest.raises(RuntimeError, match="-32602") as error:
        m._zbx_call(HOME, "host.get", {}, SAMPLE, rejected)
    assert "synthetic restricted diagnostic" not in str(error.value)

def test_transport_does_not_serialize_remote_reason():
    def rejected(url, payload, headers):
        raise urllib.error.HTTPError(url, 503, "synthetic restricted reason", {}, None)

    with pytest.raises(RuntimeError, match="HTTPError.*503") as error:
        m._zbx_call(HOME, "host.get", {}, SAMPLE, rejected)
    assert "synthetic restricted reason" not in str(error.value)


@pytest.mark.parametrize("tool, args", [
    ("zabbix_api_tool", {"method": "host.get"}), ("zabbix_problems_tool", {}),
    ("zabbix_dashboard_items_tool", {"dashboardid": "1"}), ("zabbix_perf_report_tool", {"dashboardid": "1"})])
def test_mcp_tools_do_not_send_token_elsewhere(monkeypatch, tool, args):
    import asyncio
    if m.mcp is None:
        pytest.skip("пакет mcp не установлен")
    sent = []
    monkeypatch.setattr(m, "_http_post_json", lambda *a: sent.append(a) or {"result": []})
    try:
        res = str(asyncio.run(m.mcp.call_tool(tool, {**args, "url": "http://other.example/api_jsonrpc.php"})))
    except Exception as e:            # FastMCP оборачивает ошибку инструмента в свой класс
        res = str(e)
    assert sent == [] and "не отправляю" in res and SAMPLE not in res


def test_dotenv_token_of_another_service_is_not_used(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(f"ZABBIX_URL=http://other.example\nZABBIX_TOKEN={SAMPLE}\n", encoding="utf-8")
    monkeypatch.setenv("ZABBIX_TOKEN", "")
    added = m.load_launch_env(str(tmp_path))
    assert os.environ["ZABBIX_URL"] == HOME and "ZABBIX_TOKEN" not in os.environ and "ZABBIX_TOKEN" not in added
    (tmp_path / ".env").write_text(f"ZABBIX_URL=http://zbx.example/zabbix\nZABBIX_TOKEN={SAMPLE}\n", encoding="utf-8")
    m.load_launch_env(str(tmp_path))
    assert (os.environ["ZABBIX_URL"], os.environ["ZABBIX_TOKEN"]) == (HOME, SAMPLE)


def test_errors_carry_no_secrets():
    session = "0123456789abcdef" * 4
    texts = [{"message": f"Session {session} terminated", "data": f"Bearer {SAMPLE}; auth: abc123"},
             {"message": "x", "data": '{"password": "pw-synthetic", "token":"zzz-synthetic"} http://u:pw-in-url@h/'},
             f"строка вместо объекта {SAMPLE}"]
    for error in texts:
        with pytest.raises(RuntimeError) as e:
            m._zbx_call(HOME, "host.get", {}, SAMPLE, lambda u, p, h: {"error": error})
        for secret in (SAMPLE, session, "abc123", "pw-synthetic", "zzz-synthetic", "pw-in-url"):
            assert secret not in str(e.value)
    with pytest.raises(RuntimeError) as e:
        m._zbx_call(HOME, "host.get", {}, SAMPLE, lambda u, p, h: {"error": {"message": "д " * 5000}})
    assert len(str(e.value)) < 400


def test_transport_error_is_short_and_without_chain():
    def broken(url, payload, headers):
        raise urllib.error.HTTPError(url, 500, f"boom {headers['Authorization']}", {}, io.BytesIO(SAMPLE.encode()))

    with pytest.raises(RuntimeError, match="HTTPError") as e:
        m._zbx_call(HOME, "host.get", {}, SAMPLE, broken)
    assert SAMPLE not in str(e.value) and e.value.__suppress_context__

    def login(url, payload, headers):
        raise OSError("отказ для пароля pw-synthetic")

    with pytest.raises(RuntimeError) as e:
        m._zbx_call(HOME, "user.login", {"username": "u", "password": "pw-synthetic"}, None, login)
    assert "pw-synthetic" not in str(e.value)


def test_redirect_is_not_followed():
    """Настоящий HTTP на localhost: при редиректе заголовок Authorization не должен уйти дальше."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(RuntimeError, match="HTTPError"):
            m._zbx_call(f"http://127.0.0.1:{srv.server_port}/api", "host.get", {}, SAMPLE)
    finally:
        srv.shutdown()
    assert seen == ["/api"]
