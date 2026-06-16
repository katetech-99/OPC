import json
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_npm_package_exposes_opc_bin():
    package = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))

    assert package["name"] == "@katetech-99/opc"
    assert package["publishConfig"]["access"] == "public"
    assert package["readmeFilename"] == "README.md"
    assert package["bin"]["opc"] == "./bin/opc.js"
    assert "README.md" in package["files"]
    assert "my_team/" not in package["files"]
    assert "my_team/*.py" in package["files"]
    assert "my_team/employees/profiles/**/*.md" in package["files"]
    assert "uv.lock" in package["files"]
    assert not any("runs" in file_pattern for file_pattern in package["files"])


def test_npm_launcher_runs_my_team_through_uv():
    launcher = (REPO_ROOT / "bin" / "opc.js").read_text(encoding="utf-8")

    assert launcher.startswith("#!/usr/bin/env node")
    assert '"uv"' in launcher
    assert '"run"' in launcher
    assert '"--frozen"' in launcher
    assert '"python"' in launcher
    assert '"my_team"' in launcher
    assert "OPC_ARTIFACTS_DIR" in launcher
    assert "OPC_INITIAL_CWD" in launcher
    assert "UV_PROJECT_ENVIRONMENT" in launcher


def test_npm_launcher_prints_version_without_uv():
    result = subprocess.run(
        ["node", str(REPO_ROOT / "bin" / "opc.js"), "--version"],
        check=True,
        capture_output=True,
        text=True,
    )
    package = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))

    assert result.stdout.strip() == package["version"]


def test_npm_readme_documents_setup_flow():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    assert "npm install -g @katetech-99/opc" in readme
    assert "opc setup" in readme
    assert "OPENAI_API_KEY" in readme
    assert "STITCH_API_KEY" in readme
    assert "You talk to **Olivia**" in readme
    assert "OpenHands Software Agent SDK" not in readme
