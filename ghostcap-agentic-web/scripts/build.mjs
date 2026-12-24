import { spawnSync } from "node:child_process";
import { cp, mkdir, rm, stat } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const dist = path.join(root, "dist");

function run(command, args) {
  const result = spawnSync(command, args, { cwd: root, stdio: "inherit" });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} ${args.join(" ")} exited with ${result.status}`);
}

async function copy(relative) {
  const source = path.join(root, relative);
  const target = path.join(dist, relative);
  try { await stat(source); }
  catch { throw new Error(`Required build input is missing: ${relative}`); }
  await mkdir(path.dirname(target), { recursive: true });
  await cp(source, target, { recursive: true, force: true });
}

run(process.execPath, [
  "scripts/build_network.mjs",
  "ghostcap_refunds.hocon",
  "--manifest", "agent-manifest.json",
  "--runtime", "runtime"
]);

await rm(dist, { recursive: true, force: true });
await mkdir(dist, { recursive: true });

for (const file of [
  "index.html", "styles.css", "assistant.css", "script.js", "site.js",
  "site-actions.js", "agent-manifest.json", "links.json",
  "agent-mcp.json", "ghostcap_refunds.network.json"
]) await copy(file);

for (const directory of ["runtime", "bridge", ".well-known"]) await copy(directory);

console.log("GHOSTCAP static site built in dist/.");
