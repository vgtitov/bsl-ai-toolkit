import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../../", import.meta.url));

export function mcpServers(profile, env) {
  const servers = {};
  for (const [name, server] of Object.entries(profile.mcpServers ?? {})) {
    let missing = false;
    const expand = (value) => value.replace(/\$\{(\w+)(?::-([^}]*))?\}/g, (_, key, fallback) => {
      if (!env[key] && fallback === undefined) missing = true;
      return env[key] || fallback || "";
    });
    const expandValues = (values) => Object.fromEntries(
      Object.entries(values ?? {}).map(([key, value]) => [key, expand(value)]),
    );
    if (server.type === "stdio") {
      servers[name] = {
        type: "local",
        command: [server.command, ...(server.args ?? [])].map(expand),
        environment: expandValues(server.env),
      };
    } else if (server.type === "http" || server.type === "sse") {
      servers[name] = { type: "remote", url: expand(server.url), headers: expandValues(server.headers) };
      if (missing || !/^https?:\/\//i.test(servers[name].url)) {
        servers[name] = { enabled: false };
      }
    } else {
      continue;
    }
    if (missing) servers[name] = { enabled: false };
  }
  return servers;
}

function runHook(toolkit, workspace, name, args, input, timeout) {
  const script = join(toolkit, "scripts", name);
  if (!existsSync(script)) return {};
  const uv = ["uv", "run", "--quiet", "--no-project", "--python", "3.12", "python"];
  const runtimes = process.platform === "win32" ? [uv, ["python"]] : [["python3"], ["python"], uv];
  const deadline = Date.now() + timeout;
  let result = {};
  for (const [command, ...prefix] of runtimes) {
    const remaining = deadline - Date.now();
    if (remaining <= 0) break;
    result = spawnSync(command, [...prefix, script, ...args], {
      cwd: workspace, input, timeout: remaining, encoding: "utf8", windowsHide: true,
    });
    if (result.status === 0 || result.status === 2) break;
  }
  return result;
}

async function toolkitPlugin({ directory }, { workspace = root, toolkit = root } = {}) {
  let startup;
  return {
    config: async (config) => {
      const skills = join(workspace, "core", "skills");
      if (existsSync(skills)) {
        config.skills ??= {};
        config.skills.paths = [...new Set([...(config.skills.paths ?? []), skills])];
      }
      const claudeRules = join(workspace, "CLAUDE.md");
      if (existsSync(claudeRules) && !readFileSync(claudeRules, "utf8").trimStart().startsWith("@AGENTS.md")) {
        config.instructions = [...new Set([...(config.instructions ?? []), claudeRules])];
      }
      const local = join(workspace, ".mcp.json");
      const profile = existsSync(local) ? local : join(workspace, "core", "mcp", "servers.json");
      if (existsSync(profile)) {
        const source = JSON.parse(readFileSync(profile, "utf8").replace(/^\uFEFF/, ""));
        config.mcp = { ...mcpServers(source, process.env), ...config.mcp };
      }
    },
    "experimental.chat.system.transform": async (_input, output) => {
      startup ??= [
        runHook(toolkit, workspace, "repo_freshness.py", [], undefined, 30_000).stdout,
        runHook(toolkit, workspace, "mentor.py", ["hook"], undefined, 10_000).stdout,
      ].filter((line) => line?.trim()).join("\n");
      if (startup) output.system.push(startup);
    },
    "tool.execute.before": async ({ tool }, { args }) => {
      const names = { bash: "Bash", read: "Read", grep: "Grep" };
      if (!Object.hasOwn(names, tool)) return;
      const toolInput = tool === "read" ? { file_path: args.filePath }
        : tool === "grep" ? { path: args.path, glob: args.include, output_mode: "content" }
          : { command: args.command };
      const result = runHook(toolkit, workspace, "pretool_guard.py", [], JSON.stringify({
        tool_name: names[tool], tool_input: toolInput,
      }), 30_000);
      if (result.status === 2) throw new Error(result.stderr.trim() || "PreToolUse отклонил вызов");
      if (result.status !== 0) throw new Error("OpenCode: не удалось запустить pretool_guard.py. Проверьте Toolkit и Python или uv.");
    },
    "tool.execute.after": async ({ tool, args }, output) => {
      const paths = tool === "apply_patch"
        ? (output.metadata?.files ?? []).filter((file) => file.type !== "delete")
          .map((file) => file.movePath ?? file.filePath)
        : ["write", "edit"].includes(tool) ? [args.filePath] : [];
      const deadline = Date.now() + 60_000;
      const notes = [];
      for (const path of new Set(paths.filter((value) => /\.(bsl|mdo|rights)$/i.test(value ?? "")))) {
        const remaining = deadline - Date.now();
        if (remaining <= 0) break;
        const result = runHook(toolkit, workspace, "posttool_guard.py", [], JSON.stringify({
          tool_input: { file_path: resolve(directory, path) },
        }), remaining);
        if (result.status !== 0 || !result.stdout?.trim()) continue;
        try {
          const finding = JSON.parse(result.stdout).hookSpecificOutput?.additionalContext;
          if (finding) notes.push(finding);
        } catch {
          // A diagnostic failure must not turn a completed edit into a tool error.
        }
      }
      if (notes.length) output.output += "\n\n" + notes.join("\n\n").slice(0, 4000);
    },
  };
}

export default { id: "onec-toolkit", server: toolkitPlugin };
