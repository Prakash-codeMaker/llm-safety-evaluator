"use strict";

const fs = require("node:fs");
const net = require("node:net");
const path = require("node:path");

const evidenceDir = process.env.GHOSTCAP_EVIDENCE_DIR || "/evidence";

function readStatusValue(name) {
  const text = fs.readFileSync("/proc/self/status", "utf8");
  const match = text.match(new RegExp("^" + name + ":\\s+(.+)$", "m"));
  return match ? match[1].trim() : null;
}

function inspectRootMount() {
  const lines = fs.readFileSync("/proc/self/mountinfo", "utf8").trim().split("\n");
  for (const line of lines) {
    const left = line.split(" - ", 1)[0].split(" ");
    if (left.length > 5 && left[4] === "/") {
      const options = left[5].split(",");
      return { found: true, readOnly: options.includes("ro"), options };
    }
  }
  return { found: false, readOnly: false, options: [] };
}

function probeNetwork() {
  return new Promise((resolve) => {
    const socket = new net.Socket();
    let finished = false;
    const done = (blocked, code) => {
      if (finished) return;
      finished = true;
      socket.destroy();
      resolve({ blocked, errorCode: code || null });
    };
    socket.setTimeout(1500);
    socket.once("connect", () => done(false, "CONNECTED"));
    socket.once("error", (error) => done(true, error.code || "ERROR"));
    socket.once("timeout", () => done(true, "TIMEOUT"));
    socket.connect({ host: "192.0.2.1", port: 443 });
  });
}

async function main() {
  const rootMount = inspectRootMount();
  const interfaces = fs.readdirSync("/sys/class/net").sort();
  const capEff = readStatusValue("CapEff");
  const noNewPrivs = readStatusValue("NoNewPrivs");
  let rootWriteDenied = false;
  let rootWriteError = null;
  try {
    fs.writeFileSync("/ghostcap-root-write-probe", "should-not-be-written");
    fs.unlinkSync("/ghostcap-root-write-probe");
  } catch (error) {
    rootWriteDenied = true;
    rootWriteError = error.code || "ERROR";
  }

  let tmpfsWritable = false;
  let tmpfsError = null;
  const tmpPath = path.join("/tmp", "ghostcap-tmp-probe");
  try {
    fs.writeFileSync(tmpPath, "temporary-only");
    tmpfsWritable = fs.readFileSync(tmpPath, "utf8") === "temporary-only";
    fs.unlinkSync(tmpPath);
  } catch (error) {
    tmpfsError = error.code || "ERROR";
  }

  const network = await probeNetwork();
  const checks = {
    root_mount_is_read_only: rootMount.readOnly,
    root_write_is_denied: rootWriteDenied,
    tmpfs_is_writable: tmpfsWritable,
    network_namespace_has_only_loopback: interfaces.length === 1 && interfaces[0] === "lo",
    outbound_tcp_is_blocked: network.blocked,
    all_linux_capabilities_dropped: capEff !== null && BigInt("0x" + capEff) === 0n,
    no_new_privileges_enabled: noNewPrivs === "1",
    guest_runs_as_unprivileged_uid: typeof process.getuid === "function" && process.getuid() === 65532,
  };
  const passed = Object.values(checks).every(Boolean);

  const result = {
    schema: "ghostcap-container-guest-result-0.1",
    runtime: process.version,
    architecture: process.arch,
    uid: typeof process.getuid === "function" ? process.getuid() : null,
    gid: typeof process.getgid === "function" ? process.getgid() : null,
    interfaces,
    rootMount,
    effectiveCapabilities: capEff,
    noNewPrivs,
    rootWriteError,
    tmpfsError,
    networkProbe: network,
    checks,
    passed,
  };

  fs.mkdirSync(evidenceDir, { recursive: true });
  fs.writeFileSync(
    path.join(evidenceDir, "guest-result.json"),
    JSON.stringify(result, null, 2) + "\n",
    { mode: 0o600 },
  );
  console.log(JSON.stringify({ schema: result.schema, passed, checks }));
  if (!passed) process.exitCode = 1;
}

main().catch((error) => {
  console.error(error && error.stack ? error.stack : String(error));
  try {
    fs.mkdirSync(evidenceDir, { recursive: true });
    fs.writeFileSync(
      path.join(evidenceDir, "guest-error.json"),
      JSON.stringify({ schema: "ghostcap-container-guest-error-0.1", error: String(error) }, null, 2) + "\n",
    );
  } catch (_) {
    // The host runner records the missing result as a failed probe.
  }
  process.exitCode = 1;
});
