#!/usr/bin/env node

const { spawn } = require("node:child_process");
const os = require("node:os");
const path = require("node:path");

const packageRoot = path.resolve(__dirname, "..");
const packageJson = require(path.join(packageRoot, "package.json"));
const args = process.argv.slice(2);
const invocationCwd = process.cwd();

if (args.includes("--version") || args.includes("-V")) {
  console.log(packageJson.version);
  process.exit(0);
}

if (args.includes("--help") || args.includes("-h")) {
  console.log(`OPC ${packageJson.version}

Usage:
  opc [workspace]
  opc setup
  opc config
  opc doctor
  opc --version
`);
  process.exit(0);
}

const uvEnvironment =
  process.env.UV_PROJECT_ENVIRONMENT ||
  path.join(os.homedir(), ".cache", "opc", "venv");
const artifactsDir =
  process.env.OPC_ARTIFACTS_DIR ||
  path.join(os.homedir(), ".opc", "artifacts", "my_team");

const child = spawn(
  "uv",
  ["run", "--frozen", "python", "-m", "my_team", ...args],
  {
    cwd: packageRoot,
    env: {
      ...process.env,
      OPC_ARTIFACTS_DIR: artifactsDir,
      OPC_INITIAL_CWD: process.env.OPC_INITIAL_CWD || invocationCwd,
      UV_PROJECT_ENVIRONMENT: uvEnvironment,
    },
    stdio: "inherit",
  },
);

child.on("error", (error) => {
  if (error.code === "ENOENT") {
    console.error("OPC requires uv. Install it first: https://docs.astral.sh/uv/");
    process.exit(127);
  }
  console.error(error.message);
  process.exit(1);
});

child.on("exit", (code, signal) => {
  if (signal) {
    process.kill(process.pid, signal);
    return;
  }
  process.exit(code ?? 0);
});
