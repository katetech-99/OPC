import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event as ThreadEvent, Lock
from typing import Any, cast

from pydantic import SecretStr

from my_team.actor_runtime import ActorRuntime, ActorRuntimeCancelled, ActorTask
from my_team.config import (
    DEFAULT_EMPLOYEE_MODELS,
    effective_employee_models,
    load_user_config,
    validate_employee_models,
)
from my_team.employees.factory import (
    create_ada,
    create_devin,
    create_iris,
    create_leo,
    create_maya,
    create_miles,
    create_nora,
    create_olivia,
    create_quinn,
    create_sophie,
    create_tess,
    create_victoria,
)
from my_team.opc_visualizer import OPCConversationVisualizer
from openhands.sdk import LLM, Conversation
from openhands.sdk.conversation.response_utils import get_agent_final_response
from openhands.sdk.hooks import HookConfig, HookDefinition, HookMatcher


REPO_ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS_DIR_ENV = "OPC_ARTIFACTS_DIR"


def resolve_team_artifacts_dir() -> Path:
    configured_dir = os.environ.get(ARTIFACTS_DIR_ENV)
    if configured_dir:
        return Path(configured_dir).expanduser().resolve()
    return REPO_ROOT / "artifacts" / "my_team"


TEAM_ARTIFACTS_DIR = resolve_team_artifacts_dir()
RUNS_BASE_DIR = TEAM_ARTIFACTS_DIR / "runs"
WORKTREE_BASE_DIR = TEAM_ARTIFACTS_DIR / "worktrees"
MAX_REVIEW_FIX_ROUNDS = 1
ZERO_COST_PER_TOKEN = 0.0
STITCH_MCP_CONFIG_ENV = "MY_TEAM_STITCH_MCP_CONFIG"
STITCH_MCP_SERVER_NAME_ENV = "MY_TEAM_STITCH_MCP_SERVER_NAME"
STITCH_AUTH_ENVS = (
    "STITCH_API_KEY",
    "STITCH_ACCESS_TOKEN",
    "GOOGLE_CLOUD_PROJECT",
)
STITCH_PROXY_ENVS = (
    *STITCH_AUTH_ENVS,
    "STITCH_HOST",
    "STITCH_API_URL",
    "STITCH_API_ENDPOINT",
    "STITCH_TIMEOUT_MS",
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
)
SNAPSHOT_EXCLUDED_NAMES = frozenset(
    {
        ".agent_tmp",
        ".cache",
        ".git",
        ".mypy_cache",
        ".next",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "venv",
    }
)
EMPLOYEE_MODELS = DEFAULT_EMPLOYEE_MODELS
INTERFACE_REQUIRED_HEADINGS = (
    "## UI Need Decision",
    "## Screens / States",
    "## Handoff to Ada and Devin",
)
ProgressCallback = Callable[[str], None]


class TeamRunInterrupted(Exception):
    pass


class TeamRunControl:
    def __init__(self) -> None:
        self._interrupted = ThreadEvent()
        self._lock = Lock()
        self._reason = "Boss interrupted the team run."
        self._conversations: list[Any] = []

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def is_interrupted(self) -> bool:
        return self._interrupted.is_set()

    def interrupt(self, reason: str = "Boss interrupted the team run.") -> None:
        with self._lock:
            self._reason = reason
            conversations = list(self._conversations)
            self._interrupted.set()
        for conversation in conversations:
            interrupt = getattr(conversation, "interrupt", None)
            if callable(interrupt):
                interrupt()

    def register_conversation(self, conversation: Any) -> None:
        with self._lock:
            self._conversations.append(conversation)
            should_interrupt = self._interrupted.is_set()
        if should_interrupt:
            interrupt = getattr(conversation, "interrupt", None)
            if callable(interrupt):
                interrupt()

    def unregister_conversation(self, conversation: Any) -> None:
        with self._lock:
            self._conversations = [
                active for active in self._conversations if active is not conversation
            ]

    def check_interrupted(self) -> None:
        if self.is_interrupted():
            raise TeamRunInterrupted(self.reason)


@dataclass(slots=True)
class TokenUsageSummary:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    cost: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens + self.reasoning_tokens

    def __add__(self, other: "TokenUsageSummary") -> "TokenUsageSummary":
        return TokenUsageSummary(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
            cost=self.cost + other.cost,
        )

    def is_empty(self) -> bool:
        return self.total_tokens == 0 and self.cost == 0.0


@dataclass(slots=True)
class TeamRunResult:
    final_report: str
    workspace: Path
    run_dir: Path
    change_dir: Path


def make_llm(model: str) -> LLM:
    return LLM(
        model=model,
        api_key=SecretStr(os.environ["OPENAI_API_KEY"]),
        base_url=os.environ["OPENAI_BASE_URL"],
        input_cost_per_token=ZERO_COST_PER_TOKEN,
        output_cost_per_token=ZERO_COST_PER_TOKEN,
    )


def build_team_agents(
    stitch_mcp_config: dict[str, object],
    employee_models: dict[str, str] | None = None,
) -> dict[str, Any]:
    models = employee_models or effective_employee_models()
    model_errors = validate_employee_models(models)
    if model_errors:
        raise SystemExit(
            "Invalid employee model configuration: "
            + "; ".join(model_errors)
            + ". Run `opc models setup` to fix it."
        )

    return {
        "olivia": create_olivia(make_llm(models["olivia"])),
        "victoria": create_victoria(make_llm(models["victoria"])),
        "nora": create_nora(make_llm(models["nora"])),
        "maya": create_maya(
            make_llm(models["maya"]),
            stitch_mcp_config=stitch_mcp_config,
        ),
        "leo": create_leo(make_llm(models["leo"])),
        "sophie": create_sophie(make_llm(models["sophie"])),
        "ada": create_ada(make_llm(models["ada"])),
        "miles": create_miles(make_llm(models["miles"])),
        "devin": create_devin(make_llm(models["devin"])),
        "tess": create_tess(make_llm(models["tess"])),
        "quinn": create_quinn(make_llm(models["quinn"])),
        "iris": create_iris(make_llm(models["iris"])),
    }


def load_stitch_mcp_config() -> dict[str, object]:
    raw_config = os.environ.get(STITCH_MCP_CONFIG_ENV)
    if not raw_config:
        has_api_key = bool(os.environ.get("STITCH_API_KEY"))
        has_oauth = bool(
            os.environ.get("STITCH_ACCESS_TOKEN")
            and os.environ.get("GOOGLE_CLOUD_PROJECT")
        )
        if not (has_api_key or has_oauth):
            return {}
        server_name = os.environ.get(STITCH_MCP_SERVER_NAME_ENV, "stitch")
        server_path = Path(__file__).with_name("stitch_mcp_proxy.mjs").resolve()
        server_env = {}
        for env_name in STITCH_PROXY_ENVS:
            env_value = os.environ.get(env_name)
            if env_value:
                server_env[env_name] = env_value
        return {
            "mcpServers": {
                server_name: {
                    "command": "node",
                    "args": [str(server_path)],
                    "env": server_env,
                }
            }
        }

    try:
        if raw_config.lstrip().startswith("{"):
            config = json.loads(raw_config)
        else:
            config_path = Path(raw_config).expanduser()
            config = json.loads(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit(f"Cannot read Stitch MCP config: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid Stitch MCP config JSON: {exc}") from exc

    if not isinstance(config, dict):
        raise SystemExit("Stitch MCP config must be a JSON object.")
    servers = config.get("mcpServers")
    if not isinstance(servers, dict):
        raise SystemExit("Stitch MCP config must contain mcpServers.")

    server_name = os.environ.get(STITCH_MCP_SERVER_NAME_ENV, "stitch")
    server_config = servers.get(server_name)
    if not isinstance(server_config, dict):
        raise SystemExit(f"Stitch MCP config must contain mcpServers.{server_name}.")

    return {"mcpServers": {server_name: server_config}}


def run_git(repo_path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_path), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def run_git_optional(repo_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        check=False,
        capture_output=True,
        text=True,
    )


def is_workspace_tracked_by_git(repo_path: Path, git_root: Path) -> bool:
    relative_workspace = repo_path.resolve().relative_to(git_root)
    if relative_workspace == Path("."):
        return True

    result = run_git_optional(
        git_root,
        "ls-files",
        "--",
        relative_workspace.as_posix(),
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def should_skip_snapshot_path(path: Path, source_root: Path) -> bool:
    if path.name in SNAPSHOT_EXCLUDED_NAMES:
        return True

    relative_parts = path.relative_to(source_root).parts
    return relative_parts[:2] == ("my_team", "runs") or relative_parts[:3] == (
        "artifacts",
        "my_team",
        "runs",
    )


def copy_workspace_snapshot(source_root: Path, destination_root: Path) -> None:
    destination_root.mkdir(parents=True, exist_ok=True)
    for child in source_root.iterdir():
        if should_skip_snapshot_path(child, source_root):
            continue
        target = destination_root / child.name
        if child.is_dir():
            shutil.copytree(
                child,
                target,
                symlinks=True,
                ignore=lambda current_dir, names: [
                    name
                    for name in names
                    if should_skip_snapshot_path(Path(current_dir) / name, source_root)
                ],
            )
        else:
            shutil.copy2(child, target, follow_symlinks=False)


def initialize_snapshot_git_repo(workspace_path: Path) -> None:
    subprocess.run(["git", "-C", str(workspace_path), "init"], check=True)
    subprocess.run(
        ["git", "-C", str(workspace_path), "config", "user.name", "OPC"],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(workspace_path),
            "config",
            "user.email",
            "opc@example.local",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", str(workspace_path), "add", "-A"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(workspace_path),
            "commit",
            "--allow-empty",
            "-m",
            "OPC workspace baseline",
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def create_workspace_snapshot(repo_path: Path, run_id: str) -> Path:
    workspace_path = (WORKTREE_BASE_DIR / run_id / "workspace").resolve()
    copy_workspace_snapshot(repo_path, workspace_path)
    initialize_snapshot_git_repo(workspace_path)
    return workspace_path


def create_task_worktree(repo_path: Path, run_id: str) -> Path:
    repo_path = repo_path.resolve()
    if not repo_path.exists():
        raise ValueError(f"Workspace does not exist: {repo_path}")
    if not repo_path.is_dir():
        raise ValueError(f"Workspace must be a directory: {repo_path}")

    git_root_result = run_git_optional(repo_path, "rev-parse", "--show-toplevel")
    if git_root_result.returncode != 0:
        return create_workspace_snapshot(repo_path, run_id)

    git_root = Path(git_root_result.stdout.strip()).resolve()
    if not is_workspace_tracked_by_git(repo_path, git_root):
        return create_workspace_snapshot(repo_path, run_id)

    relative_workspace = repo_path.resolve().relative_to(git_root)
    worktree_root = (WORKTREE_BASE_DIR / run_id / git_root.name).resolve()

    worktree_root.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            "git",
            "-C",
            str(git_root),
            "worktree",
            "add",
            "--detach",
            str(worktree_root),
            "HEAD",
        ],
        check=False,
    )
    if result.returncode != 0:
        return create_workspace_snapshot(repo_path, run_id)

    return (worktree_root / relative_workspace).resolve()


def slugify_change_name(task: str, fallback: str) -> str:
    words: list[str] = []
    current: list[str] = []
    for char in task.lower():
        if char.isalnum():
            current.append(char)
        elif current:
            words.append("".join(current))
            current = []
    if current:
        words.append("".join(current))

    ascii_words = [word for word in words if word.isascii()]
    slug = "-".join(ascii_words[:8]).strip("-")
    return slug or f"change-{fallback}"


def write_artifact(change_dir: Path, relative_path: str, content: str) -> Path:
    path = change_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.strip() + "\n", encoding="utf-8")
    return path


def abbreviate_number(value: int | float) -> str:
    number = int(value or 0)
    if number >= 1_000_000_000:
        scaled, suffix = number / 1_000_000_000, "B"
    elif number >= 1_000_000:
        scaled, suffix = number / 1_000_000, "M"
    elif number >= 1_000:
        scaled, suffix = number / 1_000, "K"
    else:
        return str(number)
    return f"{scaled:.2f}".rstrip("0").rstrip(".") + suffix


def token_summary_from_metrics(metrics: Any) -> TokenUsageSummary:
    usage = getattr(metrics, "accumulated_token_usage", None)
    if usage is None:
        return TokenUsageSummary(cost=float(getattr(metrics, "accumulated_cost", 0.0)))
    return TokenUsageSummary(
        prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
        completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        cache_read_tokens=int(getattr(usage, "cache_read_tokens", 0) or 0),
        cache_write_tokens=int(getattr(usage, "cache_write_tokens", 0) or 0),
        reasoning_tokens=int(getattr(usage, "reasoning_tokens", 0) or 0),
        cost=float(getattr(metrics, "accumulated_cost", 0.0) or 0.0),
    )


def format_token_summary(summary: TokenUsageSummary) -> str:
    parts = [
        f"↑ input {abbreviate_number(summary.prompt_tokens)}",
        f"↓ output {abbreviate_number(summary.completion_tokens)}",
    ]
    if summary.reasoning_tokens:
        parts.append(f"reasoning {abbreviate_number(summary.reasoning_tokens)}")
    if summary.cache_read_tokens:
        parts.append(f"cache read {abbreviate_number(summary.cache_read_tokens)}")
    if summary.cache_write_tokens:
        parts.append(f"cache write {abbreviate_number(summary.cache_write_tokens)}")
    parts.append(f"total {abbreviate_number(summary.total_tokens)}")
    parts.append(f"$ {summary.cost:.4f}" if summary.cost > 0 else "$ 0.00")
    return " • ".join(parts)


def normalize_interface_artifact(content: str, stitch_mcp_status: str) -> str:
    stripped = content.strip()
    if all(heading in stripped for heading in INTERFACE_REQUIRED_HEADINGS):
        return stripped

    lowered = stripped.lower()
    decision = (
        "not_required"
        if "not_required" in lowered or "not required" in lowered
        else "required"
    )
    stitch_usage = "not_needed" if decision == "not_required" else stitch_mcp_status
    original_output = stripped or "(Maya did not return design notes.)"

    return f"""
# Interface Brief

## UI Need Decision
{decision}

## Stitch Usage
{stitch_usage}

## User Journey
Use the original Maya notes below as the source of truth.

## Screens / States
Derive the minimum required screen and states from the original Maya notes.

## Interaction Rules
Keep interactions limited to the boss request and proposal.

## Visual Direction
Follow the original Maya visual notes.

## Component Contract
Implement only components required by the original Maya notes.

## Accessibility / Responsiveness
Provide a responsive layout and accessible text contrast for the described screen.

## Handoff to Ada and Devin
Treat the original Maya output below as the design source. If it conflicts with the
delta spec, the delta spec wins.

### Original Maya Output
{original_output}
""".strip()


def validate_spec_artifacts(change_dir: Path) -> list[str]:
    checks = {
        "business.md": (
            "## Business Fit",
            "## Success Metrics",
            "## Scope Guardrails",
        ),
        "proposal.md": ("## Why", "## What Changes", "## Capabilities", "## Impact"),
        "design.md": (
            "## Context",
            "## Goals / Non-Goals",
            "## Decisions",
            "## Risks / Trade-offs",
        ),
        "interface.md": INTERFACE_REQUIRED_HEADINGS,
        "risk.md": ("## Key Risks", "## Must Not Do", "## Approval Gate"),
        "customer_handoff.md": (
            "## Target User",
            "## Demo Path",
            "## Handoff Requirements",
        ),
        "tasks.md": ("- [ ]",),
    }
    errors: list[str] = []
    for relative_path, required_markers in checks.items():
        content = (change_dir / relative_path).read_text(encoding="utf-8")
        for marker in required_markers:
            if marker not in content:
                errors.append(f"{relative_path} is missing {marker!r}")

    spec_files = list((change_dir / "specs").glob("**/*.md"))
    if not spec_files:
        errors.append("specs/ must contain at least one delta spec file")
    for spec_file in spec_files:
        content = spec_file.read_text(encoding="utf-8")
        if "### Requirement:" not in content:
            errors.append(f"{spec_file.relative_to(change_dir)} has no requirement")
        if "#### Scenario:" not in content:
            errors.append(f"{spec_file.relative_to(change_dir)} has no scenario")
    return errors


def collect_workspace_change_summary(repo_path: Path) -> str:
    status = run_git(repo_path, "status", "--short", "--untracked-files=all")
    diff_stat = run_git(repo_path, "--no-pager", "diff", "--stat")
    diff_names = run_git(repo_path, "--no-pager", "diff", "--name-only")

    return f"""
## git status --short --untracked-files=all
{status or "(clean)"}

## git --no-pager diff --stat
{diff_stat or "(no tracked diff)"}

## git --no-pager diff --name-only
{diff_names or "(no tracked file names)"}
""".strip()


def collect_workspace_overview(repo_path: Path, limit: int = 80) -> str:
    tracked_files = run_git(repo_path, "ls-files").splitlines()
    status = run_git(repo_path, "status", "--short", "--untracked-files=all")
    top_level_entries = sorted({path.split("/", 1)[0] for path in tracked_files})
    sample_files = tracked_files[:limit]

    return f"""
## Top-level tracked entries
{chr(10).join(f"- {entry}" for entry in top_level_entries) or "- (none)"}

## Sample tracked files
{chr(10).join(f"- {path}" for path in sample_files) or "- (none)"}

## Current workspace status
{status or "(clean)"}
""".strip()


def create_employee_hook_config(role: str) -> HookConfig:
    guard_path = Path(__file__).with_name("employee_terminal_guard.py").resolve()
    command = (
        f"{shlex.quote(sys.executable)} "
        f"{shlex.quote(str(guard_path))} "
        f"{shlex.quote(role)}"
    )
    return HookConfig(
        pre_tool_use=[
            HookMatcher(
                matcher="terminal",
                hooks=[HookDefinition(command=command, timeout=5)],
            )
        ]
    )


def run_conversation(
    agent,
    workspace: str,
    message: str,
    run_dir: Path,
    name: str,
    hook_config: HookConfig | None = None,
    on_usage: Callable[[TokenUsageSummary], None] | None = None,
    control: TeamRunControl | None = None,
) -> str:
    persistence_dir = run_dir / name
    persistence_dir.mkdir(parents=True, exist_ok=True)

    conv = Conversation(
        agent=agent,
        workspace=workspace,
        persistence_dir=str(persistence_dir),
        hook_config=hook_config,
        visualizer=OPCConversationVisualizer(name),
    )

    if control is not None:
        control.register_conversation(conv)
    try:
        if control is not None:
            control.check_interrupted()
        conv.send_message(message)
        baseline_metrics = conv.state.stats.get_combined_metrics().deep_copy()
        if control is not None:
            control.check_interrupted()
        arun = getattr(conv, "arun", None)
        if callable(arun):
            asyncio.run(cast(Coroutine[Any, Any, None], arun()))
        else:
            conv.run()
        if control is not None:
            control.check_interrupted()
        if on_usage is not None:
            current_metrics = conv.state.stats.get_combined_metrics()
            usage_delta = current_metrics.diff(baseline_metrics)
            on_usage(token_summary_from_metrics(usage_delta))
        return get_agent_final_response(conv.state.events)
    finally:
        if control is not None:
            control.unregister_conversation(conv)


def review_requests_changes(review_report: str) -> bool:
    return "request_changes" in review_report.lower()


def test_requests_fail(test_report: str) -> bool:
    normalized = test_report.lower()
    return "recommendation: fail" in normalized or "recommendation：fail" in normalized


def run_actor_team(
    *,
    agents: dict[str, Any],
    repo_path: str,
    task: str,
    run_dir: Path,
    change_name: str,
    change_dir: Path,
    workspace_overview: str,
    stitch_mcp_status: str,
    progress: ProgressCallback | None = None,
    control: TeamRunControl | None = None,
) -> str:
    contents: dict[str, str] = {}
    artifact_paths: dict[str, Path] = {}
    state_lock = Lock()
    board_lock = Lock()
    token_lock = Lock()
    total_token_usage = TokenUsageSummary()

    state: dict[str, Any] = {
        "design_submitted": False,
        "quality_open": False,
        "quality_attempt": 0,
        "release_submitted": False,
        "developer_report": "",
        "test_report": "",
        "review_report": "",
        "workspace_change_summary": "",
        "final_report": "",
    }

    def emit(message: str) -> None:
        if progress is not None:
            progress(message)

    def check_interrupted() -> None:
        if control is not None:
            control.check_interrupted()

    def write_token_usage(summary: TokenUsageSummary) -> None:
        (run_dir / "token_usage.md").write_text(
            "# Token Usage\n\n"
            f"- Input tokens: {summary.prompt_tokens}\n"
            f"- Output tokens: {summary.completion_tokens}\n"
            f"- Reasoning tokens: {summary.reasoning_tokens}\n"
            f"- Cache read tokens: {summary.cache_read_tokens}\n"
            f"- Cache write tokens: {summary.cache_write_tokens}\n"
            f"- Total tokens: {summary.total_tokens}\n"
            f"- Estimated cost: {summary.cost:.6f}\n",
            encoding="utf-8",
        )

    def record_token_usage(employee: str, usage: TokenUsageSummary) -> None:
        nonlocal total_token_usage
        if usage.is_empty():
            return
        with token_lock:
            total_token_usage = total_token_usage + usage
            write_token_usage(total_token_usage)
            total = total_token_usage
        emit(
            f"Tokens: {employee.title()} +{format_token_summary(usage)} "
            f"| run total {format_token_summary(total)}"
        )

    def write_task_board(runtime: ActorRuntime) -> None:
        with board_lock:
            (run_dir / "actor_task_board.md").write_text(
                runtime.task_board_markdown(),
                encoding="utf-8",
            )

    def set_artifact(key: str, relative_path: str, content: str) -> Path:
        check_interrupted()
        path = write_artifact(change_dir, relative_path, content)
        with state_lock:
            contents[key] = content
            artifact_paths[key] = path
        emit(f"Artifact saved: {path.relative_to(run_dir)}")
        return path

    def get_content(key: str) -> str:
        check_interrupted()
        with state_lock:
            return contents[key]

    def make_handler(employee: str):
        def handler(actor_task: ActorTask) -> str:
            hook_role = actor_task.metadata.get("hook_role")
            check_interrupted()
            hook_config = (
                create_employee_hook_config(str(hook_role)) if hook_role else None
            )
            run_name = str(actor_task.metadata["run_name"])
            emit(f"{employee.title()} started: {actor_task.title}")
            try:
                result = run_conversation(
                    agents[employee],
                    repo_path,
                    actor_task.payload,
                    run_dir,
                    run_name,
                    hook_config=hook_config,
                    on_usage=lambda usage: record_token_usage(employee, usage),
                    control=control,
                )
            except TeamRunInterrupted as exc:
                emit(f"{employee.title()} interrupted: {actor_task.title}")
                raise ActorRuntimeCancelled(str(exc)) from exc
            except BaseException as exc:
                emit(f"{employee.title()} failed: {actor_task.title} ({exc})")
                raise
            check_interrupted()
            emit(f"{employee.title()} completed: {actor_task.title}")
            return result

        return handler

    runtime = ActorRuntime(
        {employee: make_handler(employee) for employee in agents},
        on_change=write_task_board,
    )

    def submit(
        employee: str,
        *,
        title: str,
        prompt: str,
        run_name: str,
        on_complete=None,
        hook_role: str | None = None,
    ) -> None:
        check_interrupted()
        metadata: dict[str, Any] = {"run_name": run_name}
        if hook_role is not None:
            metadata["hook_role"] = hook_role
        emit(f"{employee.title()} queued: {title}")
        try:
            runtime.submit(
                employee,
                title=title,
                payload=prompt,
                metadata=metadata,
                on_complete=on_complete,
            )
        except ActorRuntimeCancelled as exc:
            raise TeamRunInterrupted("Team run was interrupted.") from exc

    def maybe_start_design() -> None:
        with state_lock:
            if state["design_submitted"]:
                return
            required = (
                "boss_brief",
                "business_review",
                "proposal",
                "delta_spec",
                "interface",
                "risk_review",
                "customer_handoff",
            )
            if not all(key in contents for key in required):
                return
            state["design_submitted"] = True
            boss_brief = contents["boss_brief"]
            business_review = contents["business_review"]
            proposal = contents["proposal"]
            delta_spec = contents["delta_spec"]
            interface = contents["interface"]
            risk_review = contents["risk_review"]
            customer_handoff = contents["customer_handoff"]

        design_prompt = f"""
Ada，请基于目标 workspace 和规范返回 design.md 的 Markdown 内容。
不要创建或修改文件；编排器会把你的最终回复写入 artifacts。

目标工作区：
{repo_path}

Workspace overview:
{workspace_overview}

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

delta spec:
{delta_spec}

interface.md:
{interface}

risk.md:
{risk_review}

customer_handoff.md:
{customer_handoff}

要求：
- 不要运行命令，不能修改代码，不能运行测试。
- 只能基于 Workspace overview、用户需求和规范/经营上下文做设计。
- 如果 interface.md 要求界面，技术设计必须说明最小实现方式并遵守其组件契约。
- 如果 interface.md 标记 not_required，不要额外设计 UI。
- 必须遵守 business.md 的范围护栏、risk.md 的 Must Not Do，
  以及 customer_handoff.md 的交付要求。
- 优先选择满足需求的最小实现形态。
- 如果 interface.md 要求首页或界面，可以设计静态 HTML/CSS/JS 原型；
  否则不要默认引入 YAML、Jinja2、Web UI 或本地 LLM。
- 不能把 delta spec 中的必需 requirement 推迟到 V2 或后续扩展。
- 控制在 120 行 Markdown 内，避免阶段性周计划和大目录结构。
- 不要把 design.md 写入 workspace；只在最终回复中输出 Markdown。
- 必须说明当前代码结构、落点文件、数据流、运行入口、验证方式和迁移/回滚考虑。
- 如果新建文件，说明为什么不能复用现有入口；如果复用现有文件，说明兼容性风险。
- 不新增依赖，除非明确解释现有栈无法满足。
- 对首页/前端任务，说明静态资源策略、响应式实现、可访问性和本地查看方式。
- 对智能体/本地工具任务，说明输入样例、输出结构、错误处理和人工复核边界。
- 必须包含这些 Markdown heading：
  - ## Context
  - ## Goals / Non-Goals
  - ## Decisions
  - ## Risks / Trade-offs
  - ## Migration Plan
  - ## Open Questions
"""
        submit(
            "ada",
            title="Write technical design",
            prompt=design_prompt,
            run_name="ada_design",
            on_complete=handle_design,
        )

    def start_quality_round(attempt: int) -> None:
        attempt_suffix = "" if attempt == 0 else f"_after_fix_{attempt}"
        emit(f"Quality round {attempt + 1} started: collecting workspace changes")
        workspace_change_summary = collect_workspace_change_summary(Path(repo_path))
        with state_lock:
            state["quality_open"] = True
            state["quality_attempt"] = attempt
            state["test_report"] = ""
            state["review_report"] = ""
            state["workspace_change_summary"] = workspace_change_summary
            boss_brief = contents["boss_brief"]
            business_review = contents["business_review"]
            proposal = contents["proposal"]
            delta_spec = contents["delta_spec"]
            interface = contents["interface"]
            risk_review = contents["risk_review"]
            customer_handoff = contents["customer_handoff"]
            design = contents["design"]
            tasks = contents["tasks"]
            developer_report = state["developer_report"]

        test_prompt = f"""
Tess，请验证 Devin 对目标工作区的修改是否满足规范。

目标工作区：
{repo_path}

规范内容由编排器注入如下，不要读取 artifacts/my_team/runs/ 或 my_team/runs/ 中的文件。

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

delta spec:
{delta_spec}

interface.md:
{interface}

risk.md:
{risk_review}

customer_handoff.md:
{customer_handoff}

tasks.md:
{tasks}

Devin 输出：
{developer_report}

Workspace Change Summary:
{workspace_change_summary}

要求：
- 只运行与本次修改相关的最小必要测试。
- 不能修改代码。
- 不能读取 artifacts/my_team/runs/、my_team/runs/ 或 OpenHands event json。
- 不要使用 find 扫描仓库；根据 Workspace Change Summary 选择目标文件和测试。
- 最多运行 5 条命令；优先运行本地 CLI / py_compile / pytest / pre-commit 中最相关者。
- 如果 interface.md 要求界面，验证交互状态、可编辑内容和响应式/可访问性约束。
- 每个 requirement/scenario 至少映射到一个验证动作；如果无法验证，写入 Coverage Gaps。
- 对首页/前端任务，检查入口文件、关键文案、静态资源引用、本地打开方式和移动端线索。
- 对本地工具/智能体任务，检查正常样例、空输入/坏输入、输出字段和人工复核提示。
- 检查实现是否违反 risk.md 的 Must Not Do，
  以及是否满足 customer_handoff.md 的最小 handoff。
- 如果关键路径没有验证，Recommendation 必须是 fail。
- 输出必须包含 Test Plan、Commands Run、Results、Requirement Coverage、
  Coverage Gaps、Recommendation: pass / fail。
"""

        review_prompt = f"""
Quinn，请审查 Devin 对目标工作区的修改。

目标工作区：
{repo_path}

规范内容由编排器注入如下，不要读取 artifacts/my_team/runs/ 或 my_team/runs/ 中的文件。

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

delta spec:
{delta_spec}

interface.md:
{interface}

risk.md:
{risk_review}

customer_handoff.md:
{customer_handoff}

design.md:
{design}

tasks.md:
{tasks}

Devin 输出：
{developer_report}

Tess 输出：
(Tess 正在并行测试，尚未完成。不要仅因为缺少 Tess 输出而 request_changes；
如发现测试覆盖风险，请写入 Missing Tests。)

Workspace Change Summary:
{workspace_change_summary}

只允许执行：
终端工作目录已经是目标 workspace，不要执行 `cd`，不要使用 `&&`。
每次 terminal action 只能运行下面一条简单命令：
1. git status --short
2. git status --short --untracked-files=all
3. git --no-pager diff
4. git --no-pager diff --stat
5. git --no-pager diff --name-only

禁止：
- 读取 artifacts/my_team/runs/
- 读取 my_team/runs/
- 读取 OpenHands event json
- 审查你自己的日志
- 递归分析 conversation history
- 自由探索日志目录或全仓库文件树

审查标准：
- Blocking Issues：需求不满足、运行入口破坏、数据/分类错误、安全隐患、明显破坏现有行为。
- Non-blocking Issues：不影响主路径但影响维护性、边界体验、文案清晰度或后续扩展。
- Missing Tests：只列本次改动直接相关的测试缺口，不要求无关全量测试。
- Spec Alignment：对照老板原话、delta spec、interface/design、tasks 给出简短结论。
- Risk / Business Alignment：对照 business.md、risk.md、
  customer_handoff.md 给出简短结论。
- 只有没有 blocking issue，且测试缺口不影响核心路径，才能 approve。
- 不因为个人偏好、未要求的架构升级或可选增强 request_changes。

输出：
- Blocking Issues
- Non-blocking Issues
- Missing Tests
- Spec Alignment
- Risk / Business Alignment
- Merge Decision: approve / request_changes
"""
        submit(
            "tess",
            title=f"Test implementation round {attempt}",
            prompt=test_prompt,
            run_name=f"tess{attempt_suffix}",
            on_complete=handle_test,
            hook_role="tester",
        )
        submit(
            "quinn",
            title=f"Review implementation round {attempt}",
            prompt=review_prompt,
            run_name=f"quinn{attempt_suffix}",
            on_complete=handle_review,
            hook_role="reviewer",
        )

    def maybe_finish_quality_round() -> None:
        with state_lock:
            if not state["quality_open"]:
                return
            test_report = state["test_report"]
            review_report = state["review_report"]
            if not test_report or not review_report:
                return
            state["quality_open"] = False
            attempt = int(state["quality_attempt"])
            boss_brief = contents["boss_brief"]
            business_review = contents["business_review"]
            proposal = contents["proposal"]
            delta_spec = contents["delta_spec"]
            interface = contents["interface"]
            risk_review = contents["risk_review"]
            customer_handoff = contents["customer_handoff"]
            design = contents["design"]
            tasks = contents["tasks"]
            developer_report = state["developer_report"]

        needs_fix = review_requests_changes(review_report) or test_requests_fail(
            test_report
        )
        if needs_fix and attempt < MAX_REVIEW_FIX_ROUNDS:
            emit(f"Quality round {attempt + 1} requested fixes")
            fix_prompt = f"""
Devin，请只修复 Tess 或 Quinn 指出的 blocking issues。

目标工作区：
{repo_path}

规范内容由编排器注入如下，不要读取 artifacts/my_team/runs/ 或 my_team/runs/ 中的文件。

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

delta spec:
{delta_spec}

interface.md:
{interface}

risk.md:
{risk_review}

customer_handoff.md:
{customer_handoff}

design.md:
{design}

tasks.md:
{tasks}

当前 Devin 输出：
{developer_report}

Tess 输出：
{test_report}

Quinn 输出：
{review_report}

要求：
- 只处理 Tess/Quinn 的 blocking issues。
- 不做无关重构。
- 禁止读取 artifacts/my_team/runs/、my_team/runs/ 或 OpenHands event json。
- 写文件必须使用 FileEditor，终端只用于查看状态、创建必要目录和运行验证。
- 不要用 heredoc、重定向、`python -c` 或临时脚本做调试。
- 同一问题最多做 2 次定向探查；定位到根因后直接修复并重新验证。
- 缺少目录时，只能运行 `mkdir -p relative/path` 创建目标目录。
- 不要因为终端命令被拒绝就擅自改变计划中的交付路径。
- 如果 blocking issue 涉及界面，必须继续遵守 interface.md 的组件契约和交互状态。
- 如果 blocking issue 涉及风险、业务范围或客户交付，必须继续遵守对应 artifact。
- 修复后成功运行一次目标 demo 和必要验证即可停止。
- 如果某个 issue 不是 blocking 或与本次任务无关，不要扩大修复范围；
  在最终报告说明未处理原因。
- 修复后不要削弱样例、测试或规格要求来让结果通过。
- 最后输出 Completed Tasks、Files Changed、How to Run、Validation、Risks / Follow-ups。
"""
            submit(
                "devin",
                title=f"Fix blocking issues round {attempt + 1}",
                prompt=fix_prompt,
                run_name=f"devin_fix_{attempt + 1}",
                on_complete=lambda result: handle_developer(result, attempt + 1),
                hook_role="developer",
            )
            return

        emit(f"Quality round {attempt + 1} finished")
        submit_release()

    def submit_release() -> None:
        with state_lock:
            if state["release_submitted"]:
                return
            state["release_submitted"] = True
            boss_brief = contents["boss_brief"]
            business_review = contents["business_review"]
            proposal = contents["proposal"]
            delta_spec = contents["delta_spec"]
            interface = contents["interface"]
            risk_review = contents["risk_review"]
            customer_handoff = contents["customer_handoff"]
            design = contents["design"]
            tasks = contents["tasks"]
            developer_report = state["developer_report"]
            test_report = state["test_report"]
            review_report = state["review_report"]
            artifact_lines = "\n".join(
                f"- {name}: {path}" for name, path in artifact_paths.items()
            )

        release_prompt = f"""
Iris，请基于团队全部输出，生成老板可直接阅读的成果交付报告。
这不是团队状态汇报；老板只关心实际成果、客户需求是否被满足、如何查看/试用、
以及是否建议继续给客户演示。

目标工作区：
{repo_path}

内部 artifact paths，仅供你理解上下文，不要作为报告主体：
{artifact_lines}

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

delta spec:
{delta_spec}

interface.md:
{interface}

risk.md:
{risk_review}

customer_handoff.md:
{customer_handoff}

design.md:
{design}

tasks.md:
{tasks}

Devin 最终输出：
{developer_report}

Tess 最终输出：
{test_report}

Quinn 最终输出：
{review_report}

要求：
- 如果 Quinn 的 Merge Decision 是 request_changes，或 Tess 的 Recommendation 是 fail，
  必须用老板语言说明“暂不建议给客户演示”，并列出影响实际成果的缺口。
- 如果成果可用，写清楚如何运行/查看、打开后能看到什么、用什么样例判断价值。
- 如果成果只部分满足，明确哪些客户需求已满足、哪些没有满足、缺口影响多大。
- 不要把员工名、任务流、artifact 路径、内部状态作为报告主体。
- 不要输出 `Delivery Status: ready / blocked`。
- 对首页/视觉任务，说明页面效果、首屏表达、关键区块、移动端和本地查看方式。
- 对智能体/本地工具任务，说明输入方式、输出能力、样例、解释字段、
  人工复核边界和省时价值。
- 必须总结商业价值是否被满足、主要风险是否有防护、客户如何试用和反馈。
- 输出必须包含这些 Markdown heading：
  - # 给老板的成果交付报告
  - ## 实际成果
  - ## 客户需求满足情况
  - ## 如何查看 / 试用
  - ## 核心验证结果
  - ## 当前限制与风险
  - ## 建议老板下一步
"""
        submit(
            "iris",
            title="Prepare boss delivery report",
            prompt=release_prompt,
            run_name="iris",
            on_complete=handle_release,
        )

    def handle_boss_brief(boss_brief: str) -> None:
        set_artifact("boss_brief", "boss_brief.md", boss_brief)
        business_prompt = f"""
Victoria，请基于老板原话和 Olivia brief 返回 business.md 的 Markdown 内容。
不要创建或修改文件；编排器会把你的最终回复写入 artifacts。

Change name:
{change_name}

老板原话：
{task}

Olivia brief:
{boss_brief}

要求：
- 从真实 OPC 经营角度判断这个任务是否值得做、为谁做、怎样算成功。
- 不写产品 requirements，不写技术方案，不写开发任务。
- 明确目标客户/使用者、价值假设、成功指标、范围护栏和商业风险。
- 如果任务范围过大，提出更小但能验证价值的 MVP 边界。
- 如果是首页/视觉任务，重点评估定位、可信信号、CTA 和客户评价标准。
- 如果是智能体/内部工具，重点评估节省时间、错误成本、人工复核和复用价值。
- 必须包含这些 Markdown heading：
  - ## Business Fit
  - ## Target Customer / User
  - ## Value Hypothesis
  - ## Success Metrics
  - ## Scope Guardrails
  - ## Open Business Risks
"""
        submit(
            "victoria",
            title="Assess business fit",
            prompt=business_prompt,
            run_name="victoria_business",
            on_complete=handle_business_review,
        )

    def handle_business_review(business_review: str) -> None:
        set_artifact("business_review", "business.md", business_review)
        boss_brief = get_content("boss_brief")
        proposal_prompt = f"""
Nora，请基于 Olivia brief 和 business.md 返回 proposal.md 的 Markdown 内容。
不要创建或修改文件；编排器会把你的最终回复写入 artifacts。

Change name:
{change_name}

老板原话：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

要求：
- 使用轻量 OpenSpec 风格。
- 只定义为什么做、改什么、涉及哪些能力、影响面。
- 不要写实现细节。
- 必须遵守 business.md 的 Scope Guardrails，不要把商业风险写成必做需求。
- 不要擅自改变回复草稿语言；如果用户未指定，默认与老板原话语言一致。
- 不要同时要求多种输入格式、多语言、UI 或外部依赖，除非老板明确提出。
- 必须只选择一种输入格式，并在 proposal 中保持一致。
- 未指定项选择最小可演示方案。
- 明确本轮非目标；不要把 open questions、nice-to-have 或后续增强写成必须交付。
- 如果是首页/视觉任务，能力应聚焦视觉表达、响应式、静态交付和本地查看。
- 如果是业务智能体，能力应聚焦输入、判断维度、输出解释和人工复核。
- Impact 要说明影响到的用户、文件/入口类型、验证方式和潜在风险，不写泛泛价值口号。
- 必须包含这些 Markdown heading：
  - ## Why
  - ## What Changes
  - ## Capabilities
  - ## Impact
"""
        submit(
            "nora",
            title="Write proposal",
            prompt=proposal_prompt,
            run_name="nora_proposal",
            on_complete=handle_proposal,
        )

    def handle_proposal(proposal: str) -> None:
        set_artifact("proposal", "proposal.md", proposal)
        boss_brief = get_content("boss_brief")
        business_review = get_content("business_review")
        spec_prompt = f"""
Nora，请基于 proposal.md 返回 delta spec 的 Markdown 内容。
不要创建或修改文件；编排器会把你的最终回复写入 artifacts。

Change name:
{change_name}

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

要求：
- 创建一个聚合 delta spec，使用 `# Delta for {change_name}` 作为标题。
- 使用 ADDED/MODIFIED/REMOVED Requirements。
- 每个 requirement 标题必须精确使用 `### Requirement: R1 名称` 格式。
- 每个 requirement 必须有至少一个 `#### Scenario:`。
- 场景必须使用 WHEN/THEN，必要时加 GIVEN/AND。
- 不要擅自改变回复草稿语言；如果用户未指定，默认与老板原话语言一致。
- 不要把 open questions 写成必须实现的 requirements。
- 输入格式必须只选择一种最小格式，并沿用 proposal 的选择。
- 不要同时写 JSON 和纯文本等多个输入格式 scenario，除非老板明确要求。
- 每个 requirement 都必须能被后续测试或审查验证；避免只写“高级感”“更智能”等不可判定词。
- 首页/视觉任务的 scenario 应验证首屏信息、必要区块、响应式和本地可查看，
  不要求复杂交互。
- 本地工具/智能体任务的 scenario 应覆盖正常输入、关键边界输入、输出字段和人工复核提示。
- 如果 proposal 中有非目标或假设，不要把它们升级成 requirements。
- 示例：
  - `### Requirement: R1 批量消息输入`
  - `#### Scenario: 用户通过 JSON 输入消息`
"""
        interface_prompt = f"""
Maya，请基于 Olivia brief、business.md 和 proposal 返回 interface.md 的 Markdown 内容。
不要创建或修改文件；编排器会把你的最终回复写入 artifacts。

目标工作区：
{repo_path}

Stitch MCP status:
{stitch_mcp_status}

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

说明：
- Nora 正在并行编写 delta spec；后续如果有冲突，以 delta spec 的必需 requirement 为准。
- 你不能新增产品需求、输入格式、外部服务或多语言要求。

要求：
- 先判断当前任务是否需要用户界面；不需要时明确写 `not_required`。
- 如果需要界面，给出屏幕/状态、用户流程、组件契约、响应式和可访问性约束。
- 如果 Stitch MCP 可用，可以用它辅助生成或细化 UI 方向。
- 如果 Stitch MCP 不可用，输出可直接复制到 Stitch 的 prompt 和设计 brief。
- 不要把原型扩大成营销官网、完整品牌系统或复杂设计系统；
  如果老板明确要求品牌首页或营销首页，则只围绕该首页做视觉设计。
- 如果使用 Stitch，写清楚调用了哪些 Stitch 工具、项目/屏幕线索
  和对 Ada/Devin 的可执行交接。
- 如果 Stitch 调用失败或不可用，不要阻塞；输出清楚的 fallback design brief。
- 首页任务必须覆盖首屏、关键区块、视觉方向、移动端、品牌信任和本地静态交付边界。
- 工具/工作台任务必须覆盖信息层级、核心操作、空态/错误态、状态反馈和可访问性。
- 不依赖远程字体、私有图片、外部服务或不可本地复现的素材。
- 必须包含这些 Markdown heading：
  - ## UI Need Decision
  - ## Stitch Usage
  - ## User Journey
  - ## Screens / States
  - ## Interaction Rules
  - ## Visual Direction
  - ## Component Contract
  - ## Accessibility / Responsiveness
  - ## Handoff to Ada and Devin
"""
        risk_prompt = f"""
Leo，请基于 Olivia brief、business.md 和 proposal 返回 risk.md 的 Markdown 内容。
不要创建或修改文件；编排器会把你的最终回复写入 artifacts。

目标工作区：
{repo_path}

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

要求：
- 从真实公司运营角度识别交付、合规、安全、隐私、声誉和客户误用风险。
- 不要写法律意见，不要扩大产品范围，不要创建需求。
- 区分 blocking risk 和可接受原型风险。
- 如果涉及客户数据、消息、交易、个人信息、自动决策或第三方服务，必须写出防护边界。
- 如果是静态首页，重点检查品牌误导、版权素材、隐私表单和追踪是否超范围。
- 必须包含这些 Markdown heading：
  - ## Risk Level
  - ## Key Risks
  - ## Must Not Do
  - ## Required Safeguards
  - ## Verification Checks
  - ## Approval Gate
"""
        customer_prompt = f"""
Sophie，请基于 Olivia brief、business.md 和 proposal 返回 customer_handoff.md。
不要创建或修改文件；编排器会把你的最终回复写入 artifacts。

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

要求：
- 从真实客户采用角度说明谁会用、如何演示、如何上手、如何判断是否有价值。
- 不承诺未实现功能，不写夸大宣传，不新增产品需求。
- 给出 60 秒 demo path，帮助老板快速判断成果是否可用。
- 首页/品牌页要说明首屏信号、CTA、可信点和客户会问的问题。
- 智能体/工具要说明输入样例、输出解释、人工复核和反馈问题。
- 必须包含这些 Markdown heading：
  - ## Target User
  - ## Demo Path
  - ## Adoption Notes
  - ## Customer-Facing Copy
  - ## Feedback Questions
  - ## Handoff Requirements
"""
        submit(
            "nora",
            title="Write delta spec",
            prompt=spec_prompt,
            run_name="nora_specs",
            on_complete=handle_delta_spec,
        )
        submit(
            "maya",
            title="Design interface",
            prompt=interface_prompt,
            run_name="maya_interface",
            on_complete=handle_interface,
        )
        submit(
            "leo",
            title="Assess delivery risk",
            prompt=risk_prompt,
            run_name="leo_risk",
            on_complete=handle_risk_review,
        )
        submit(
            "sophie",
            title="Prepare customer handoff",
            prompt=customer_prompt,
            run_name="sophie_customer",
            on_complete=handle_customer_handoff,
        )

    def handle_delta_spec(delta_spec: str) -> None:
        set_artifact("delta_spec", "specs/change/spec.md", delta_spec)
        maybe_start_design()

    def handle_interface(interface: str) -> None:
        set_artifact(
            "interface",
            "interface.md",
            normalize_interface_artifact(interface, stitch_mcp_status),
        )
        maybe_start_design()

    def handle_risk_review(risk_review: str) -> None:
        set_artifact("risk_review", "risk.md", risk_review)
        maybe_start_design()

    def handle_customer_handoff(customer_handoff: str) -> None:
        set_artifact("customer_handoff", "customer_handoff.md", customer_handoff)
        maybe_start_design()

    def handle_design(design: str) -> None:
        set_artifact("design", "design.md", design)
        boss_brief = get_content("boss_brief")
        business_review = get_content("business_review")
        proposal = get_content("proposal")
        delta_spec = get_content("delta_spec")
        interface = get_content("interface")
        risk_review = get_content("risk_review")
        customer_handoff = get_content("customer_handoff")
        tasks_prompt = f"""
Miles，请基于全部 artifacts 返回 tasks.md 的 Markdown 内容。
不要创建或修改文件；编排器会把你的最终回复写入 artifacts。

Change name:
{change_name}

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

delta spec:
{delta_spec}

interface.md:
{interface}

risk.md:
{risk_review}

customer_handoff.md:
{customer_handoff}

design.md:
{design}

要求：
- 使用 `- [ ] X.Y Task description` 格式。
- 按依赖顺序分组，任务要小且可验证。
- 每个 requirement/scenario 至少映射到一个任务。
- 如果 interface.md 要求界面，至少有一个任务覆盖界面实现和交互状态。
- 任务总数优先控制在 8 个以内。
- 不要把设计中的可选扩展拆成必须完成的任务。
- 如果 design/interface 与 delta spec 冲突，以 delta spec 的必需 requirement 为准。
- 必须覆盖 business.md 的成功指标、risk.md 的必要防护、
  customer_handoff.md 的 handoff 要求。
- 每个任务必须包含可观察退出条件，例如文件、入口、样例、测试或页面状态。
- 首页任务不要拆出后端、数据库、登录或表单提交，除非老板明确要求。
- 智能体/本地工具任务必须覆盖输入样例、核心判断、输出解释和人工复核边界。
- 必须包含 Tasks、Dependencies、Verification Mapping、Risks 四部分。
"""
        submit(
            "miles",
            title="Plan implementation tasks",
            prompt=tasks_prompt,
            run_name="miles_tasks",
            on_complete=handle_tasks,
        )

    def handle_tasks(tasks: str) -> None:
        set_artifact("tasks", "tasks.md", tasks)
        validation_errors = validate_spec_artifacts(change_dir)
        if validation_errors:
            formatted_errors = "\n".join(f"- {error}" for error in validation_errors)
            raise RuntimeError(f"Spec artifacts are invalid:\n{formatted_errors}")
        emit("Spec artifacts validated")

        boss_brief = get_content("boss_brief")
        business_review = get_content("business_review")
        proposal = get_content("proposal")
        delta_spec = get_content("delta_spec")
        interface = get_content("interface")
        risk_review = get_content("risk_review")
        customer_handoff = get_content("customer_handoff")
        design = get_content("design")
        dev_prompt = f"""
Devin，请根据规范 artifacts 完成开发任务。

目标工作区：
{repo_path}

规范内容由编排器注入如下，不要读取 artifacts/my_team/runs/ 或 my_team/runs/ 中的文件。

用户需求：
{task}

Olivia brief:
{boss_brief}

business.md:
{business_review}

proposal.md:
{proposal}

delta spec:
{delta_spec}

interface.md:
{interface}

risk.md:
{risk_review}

customer_handoff.md:
{customer_handoff}

design.md:
{design}

tasks.md:
{tasks}

工作要求：
1. 先查看项目结构；
2. 找到相关文件；
3. 实现最小必要修改；
4. 如有测试条件，运行测试；
5. 禁止读取 artifacts/my_team/runs/、my_team/runs/ 和任何 OpenHands event json；
6. 按 tasks.md 的 task ID 报告完成情况；
7. 最后输出修改摘要、测试结果和风险。
8. 优先使用最小本地实现；如果 interface.md 要求首页或界面，
   可以使用静态 HTML/CSS/JS，不要引入外部依赖或不必要目录层级。
9. 如果上游设计偏复杂，只实现满足用户需求和 delta spec 的最小可演示原型。
10. 终端只用于查看状态、创建必要目录和运行验证；写文件必须使用 FileEditor。
11. 不要用 heredoc、重定向、`python -c` 或临时脚本做调试。
12. 同一问题最多做 2 次定向探查；定位到根因后直接修复并重新验证。
13. 处理中文关键词时，不要使用 `\\b` 词边界或带空格的 `a | b` 正则分支；
    除非空格本身就是要匹配的内容。
14. 除非用户明确要求英文或多语言，面向客服的回复草稿默认使用老板原话语言。
15. 缺少目录时，只能运行 `mkdir -p relative/path` 创建目标目录。
16. 不要因为终端命令被拒绝就擅自改变计划中的交付路径。
17. 不要通过削弱或改窄真实样本来掩盖分类缺陷；优先修复规则。
18. 成功运行一次目标 demo 和必要验证后停止，不要为了漂亮分布继续调样本。
19. 如果 interface.md 要求界面，必须按其中的组件契约和交互状态实现最小可用界面。
20. 不要删除或覆盖用户已有无关改动；遇到冲突时绕开无关文件并在最终报告说明。
21. 如果任务是静态首页，交付必须包含本地可打开入口、关键区块、响应式样式和查看说明。
22. 如果任务是智能体/业务工具，交付必须包含示例输入、输出解释和人工复核提示。
23. 必须遵守 risk.md 的 Must Not Do，并满足 customer_handoff.md 的最小 handoff 要求。
24. 最终输出必须包含 Completed Tasks、Files Changed、How to Run、
    Validation、Risks / Follow-ups。
"""
        submit(
            "devin",
            title="Implement planned tasks",
            prompt=dev_prompt,
            run_name="devin",
            on_complete=lambda result: handle_developer(result, 0),
            hook_role="developer",
        )

    def handle_developer(developer_report: str, attempt: int) -> None:
        with state_lock:
            state["developer_report"] = developer_report
        start_quality_round(attempt)

    def handle_test(test_report: str) -> None:
        with state_lock:
            state["test_report"] = test_report
        maybe_finish_quality_round()

    def handle_review(review_report: str) -> None:
        with state_lock:
            state["review_report"] = review_report
        maybe_finish_quality_round()

    def handle_release(final_report: str) -> None:
        verify_path = write_artifact(change_dir, "verify.md", final_report)
        (run_dir / "team_summary.md").write_text(final_report, encoding="utf-8")
        emit(f"Artifact saved: {verify_path.relative_to(run_dir)}")
        emit("Release summary saved")
        with state_lock:
            state["final_report"] = final_report

    boss_brief_prompt = f"""
Olivia，这是老板直接交给你的需求。请整理成内部工作简报。

老板原话：
{task}

要求：
- 不要补写工程实现细节。
- 明确业务目标、交付物、约束、成功信号和关键假设。
- 如果老板没有说清楚，列为 assumptions/open questions，不要阻塞团队启动。
- 不要把 open questions 扩大成交付范围；默认选择最小可演示方案。
- 禁止默认英文或多语言模板；如果老板没有指定，回复草稿语言必须与老板原话语言一致。
- 只能给团队推荐一种默认输入格式，不要同时推荐多种备选格式。
- 判断任务类型：静态首页、可交互前端、本地工具、业务智能体、修复/优化、数据处理。
- 如果老板强调“只要首页/看设计效果”，不要要求登录、表单提交、后台或复杂功能。
- 必须写清楚 Scope Boundaries，防止后续员工扩范围。
- 输出必须包含 Boss Intent、Business Context、Desired Outcome、Constraints、
  Success Signals、Scope Boundaries、Open Questions / Assumptions、
  Internal Brief for Team。
"""

    runtime.start()
    try:
        submit(
            "olivia",
            title="Prepare boss brief",
            prompt=boss_brief_prompt,
            run_name="olivia",
            on_complete=handle_boss_brief,
        )
        runtime.wait_until_idle()
    except ActorRuntimeCancelled as exc:
        if control is not None and control.is_interrupted():
            raise TeamRunInterrupted(control.reason) from exc
        raise
    finally:
        if control is not None and control.is_interrupted():
            runtime.cancel()
        runtime.stop()

    with state_lock:
        final_report = str(state["final_report"])
    if not final_report:
        raise RuntimeError("Team finished without a release summary.")
    return final_report


def run_team_task(
    source_repo_path: Path,
    task: str,
    *,
    progress: ProgressCallback | None = None,
    reuse_workspace: bool = False,
    control: TeamRunControl | None = None,
) -> TeamRunResult:
    def emit(message: str) -> None:
        if progress is not None:
            progress(message)

    def check_interrupted() -> None:
        if control is not None:
            control.check_interrupted()

    load_user_config()
    employee_models = effective_employee_models()
    model_errors = validate_employee_models(employee_models)
    if model_errors:
        raise RuntimeError(
            "Invalid employee model configuration: "
            + "; ".join(model_errors)
            + ". Run `opc models setup` to fix it."
        )

    source_repo_path = source_repo_path.resolve()
    check_interrupted()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    run_dir = RUNS_BASE_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    emit(f"Run created: {run_dir}")

    (run_dir / "user_task.md").write_text(task, encoding="utf-8")
    check_interrupted()
    if reuse_workspace:
        repo_path = str(source_repo_path)
        emit(f"Project workspace restored: {repo_path}")
    else:
        repo_path = str(create_task_worktree(source_repo_path, run_id))
        emit(f"Isolated worktree ready: {repo_path}")
    check_interrupted()
    workspace_overview = collect_workspace_overview(Path(repo_path))
    stitch_mcp_config = load_stitch_mcp_config()
    change_name = slugify_change_name(task, run_id)
    change_dir = run_dir / "artifacts" / change_name

    model_report = "\n".join(
        f"- {employee}: {model}" for employee, model in employee_models.items()
    )
    (run_dir / "employee_models.md").write_text(model_report + "\n", encoding="utf-8")
    stitch_mcp_status = "configured" if stitch_mcp_config else "not_configured"
    (run_dir / "employee_integrations.md").write_text(
        f"- maya.stitch_mcp: {stitch_mcp_status}\n",
        encoding="utf-8",
    )
    emit(f"Stitch MCP: {stitch_mcp_status}")

    check_interrupted()
    agents = build_team_agents(stitch_mcp_config, employee_models)
    emit("Team assembled")
    final_report = run_actor_team(
        agents=agents,
        repo_path=repo_path,
        task=task,
        run_dir=run_dir,
        change_name=change_name,
        change_dir=change_dir,
        workspace_overview=workspace_overview,
        stitch_mcp_status=stitch_mcp_status,
        progress=progress,
        control=control,
    )
    return TeamRunResult(
        final_report=final_report,
        workspace=Path(repo_path),
        run_dir=run_dir,
        change_dir=change_dir,
    )


def main() -> None:
    if len(sys.argv) < 3:
        print("Usage: uv run python -m my_team.run_team <repo_path> <task>")
        sys.exit(1)

    result = run_team_task(
        Path(sys.argv[1]).resolve(),
        " ".join(sys.argv[2:]),
    )

    print(result.final_report)
    print()
    print("Internal records:")
    print(f"- Product workspace: {result.workspace}")
    print(f"- Run records: {result.run_dir}")
    print(f"- Spec artifacts: {result.change_dir}")
    return


if __name__ == "__main__":
    main()
