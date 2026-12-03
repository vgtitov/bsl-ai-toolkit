import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import plugin, { mcpServers } from "../.opencode/plugins/onec-toolkit.js";

test("adapts the shared MCP profile without losing arguments, defaults or headers", () => {
  const servers = mcpServers({ mcpServers: {
    local: {
      type: "stdio", command: "uv", args: ["run", "${ROOT}/code.py"],
      env: { MEMORY: "${MEMORY:-4096}", OPTIONAL: "${OPTIONAL:-}" },
    },
    remote: {
      type: "sse", url: "${MCP_URL}", headers: { Authorization: "Bearer ${VALUE}" },
    },
    unavailable: { type: "stdio", command: "uv", args: ["${NOT_SET}"] },
  } }, { ROOT: "dir with spaces", VALUE: "fixture", MCP_URL: "https://example.test/mcp" });
  assert.deepEqual(servers, {
    local: { type: "local", command: ["uv", "run", "dir with spaces/code.py"],
      environment: { MEMORY: "4096", OPTIONAL: "" } },
    remote: { type: "remote", url: "https://example.test/mcp",
      headers: { Authorization: "Bearer fixture" } },
    unavailable: { enabled: false },
  });
});

test("reports the shared BSL guard findings for a multi-file edit", async () => {
  const directory = mkdtempSync(join(tmpdir(), "toolkit-opencode-"));
  try {
    const filePath = join(directory, "Модуль.bsl");
    writeFileSync(filePath, "Для Каждого С Из Т Цикл\n    Р = Запрос.Выполнить();\nКонецЦикла;\n");
    const hooks = await plugin.server({ directory });
    const output = { output: "edited", metadata: { files: [{ filePath, type: "add" }] } };
    await hooks["tool.execute.after"]({ tool: "apply_patch", args: {} }, output);
    assert.match(output.output, /bsl_guard/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("refuses a read of an env file before the tool executes", async () => {
  const hooks = await plugin.server({ directory: process.cwd() });
  await assert.rejects(hooks["tool.execute.before"]({ tool: "read" }, {
    args: { filePath: "/synthetic/.env" },
  }), /\.env/);
});

test("refuses the guarded tool when the guard cannot be launched", async () => {
  const directory = mkdtempSync(join(tmpdir(), "toolkit-opencode-"));
  try {
    const hooks = await plugin.server({ directory }, { workspace: directory, toolkit: directory });
    await assert.rejects(hooks["tool.execute.before"]({ tool: "read" }, {
      args: { filePath: "file.txt" },
    }), /pretool_guard\.py/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
