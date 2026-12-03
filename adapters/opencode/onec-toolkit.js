import { resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

export default {
  id: "onec-toolkit",
  async server(input) {
    const toolkit = process.env.ONEC_TOOLKIT_DIR;
    if (!toolkit) throw new Error("OpenCode: задайте ONEC_TOOLKIT_DIR из онборда");
    const source = pathToFileURL(resolve(toolkit, ".opencode/plugins/onec-toolkit.js"));
    const { default: plugin } = await import(source.href);
    return plugin.server(input, { workspace: fileURLToPath(new URL("../../", import.meta.url)), toolkit });
  },
};
