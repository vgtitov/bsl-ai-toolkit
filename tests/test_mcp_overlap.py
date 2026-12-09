"""Non-gating MCP overlap diagnostics; no MCP processes or sockets needed."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mcp_overlap.py"


def run_config(tmp_path, text, suffix=".json"):
    config = tmp_path / ("case" + suffix)
    config.write_text(text, encoding="utf-8")
    before = config.read_bytes()
    result = subprocess.run([sys.executable, "-B", str(SCRIPT), str(config)],
                            capture_output=True, text=True, timeout=5)
    assert config.read_bytes() == before
    return result


def test_identical_stdio_with_two_aliases_is_advisory(tmp_path):
    launch = {"type":"stdio","command":"must-not-run","args":["/abs/test.py"],
              "env":{"TOKEN":"secret-stdout-canary"}}
    r=run_config(tmp_path,json.dumps({"mcpServers":{"existing":launch,
                 "new-alias":{"//":"ignored",**launch},"disabled":{"enabled":False,**launch}}}))
    assert r.returncode==0,r.stderr
    report=json.loads(r.stdout)
    assert report["groups"]==[{"transport":"stdio","aliases":["existing","new-alias"]}]
    assert "secret-stdout-canary" not in r.stdout+r.stderr and "must-not-run" not in r.stdout+r.stderr


def test_distinct_bindings_or_scope_are_not_called_duplicates(tmp_path):
    a={"url":"https://not-called.invalid/api","headers":{"Authorization":"x-secret"}}
    b={"type":"stdio","command":"q","args":["run","bsl","diagnostics"]}
    r=run_config(tmp_path,json.dumps({"servers":{"a":a,"b":b,
      "another-token":{**a,"headers":{"Authorization":"y-secret"}},
      "different-tools":{**a,"enabled_tools":["read"]},
      "different-transport":{**a,"type":"sse"},
      "lsp":{**b,"args":["run","bsl","mcp"]}}}))
    assert r.returncode==0,r.stderr
    assert json.loads(r.stdout)["groups"]==[]
    assert "not-called.invalid" not in r.stdout+r.stderr and "-secret" not in r.stdout+r.stderr


def test_exact_duplicate_url_and_opaque_config_alias(tmp_path):
    endpoint={"type":"sse","url":"https://never-resolve.invalid/SECRET","headers":{"Token":"secret"}}
    r=run_config(tmp_path,json.dumps({"mcpServers":{"bad-\nname":endpoint,"one":endpoint,"two":endpoint}}))
    assert r.returncode==0,r.stderr
    assert json.loads(r.stdout)["groups"]==[{"transport":"sse","aliases":["one","two"]}]
    assert "SECRET" not in r.stdout+r.stderr and "bad-" not in r.stdout+r.stderr


def test_local_codex_toml_and_order_of_environment_keys(tmp_path):
    r=run_config(tmp_path, '''
[mcp_servers.old]
command = "uv"
args = ["run", "tool.py"]
env = { B = "two", A = "one" }
[mcp_servers.alias]
command = "uv"
args = ["run", "tool.py"]
env = { A = "one", B = "two" }
''', ".toml")
    assert r.returncode==0,r.stderr
    assert json.loads(r.stdout)["groups"]==[{"transport":"stdio","aliases":["alias","old"]}]


@pytest.mark.parametrize("text,suffix",[
    ('{"mcpServers":{"same":{"command":"secret"},"same":{"command":"secret"}}}',".json"),
    ('{"mcpServers":[]}',".json"),
    ('{"servers":{},"mcpServers":{}}',".json"),
    ("[mcp_servers.same]\ncommand=\"secret\"\ncommand=\"secret\"\n",".toml"),
])
def test_malformed_or_ambiguous_config_never_prints_payload(tmp_path,text,suffix):
    r=run_config(tmp_path,text,suffix)
    assert r.returncode==2
    assert "secret" not in r.stdout+r.stderr and not r.stdout


def test_unselected_mcp_is_not_an_error_or_install_suggestion(tmp_path):
    r = run_config(tmp_path, '{"unrelatedSettings": {}}')
    assert r.returncode == 0 and not r.stderr
    assert json.loads(r.stdout) == {"v":1, "checked":0, "skipped":0, "groups":[]}
