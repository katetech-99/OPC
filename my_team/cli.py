from __future__ import annotations

import os
import readline
import select
import shlex
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from getpass import getpass
from pathlib import Path
from threading import Event as ThreadEvent, Lock, Thread
from typing import TYPE_CHECKING

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import ANSI as PromptANSI
from prompt_toolkit.shortcuts import CompleteStyle
from rich import box
from rich.console import Console, Group
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from my_team.config import (
    DEFAULT_EMPLOYEE_MODELS,
    MODEL_ENV_KEYS,
    REQUIRED_ENV_KEYS,
    STITCH_ENV_KEYS,
    config_path,
    config_status,
    effective_employee_models,
    employee_model_env_key,
    employee_models_from_values,
    load_user_config,
    redact_secret,
    validate_employee_models,
    write_user_config,
)
from my_team.employee_display import (
    EmployeeDisplay,
    employee_badge,
    employee_display,
)
from my_team.employees.prompt_loader import EMPLOYEE_NAMES, PROFILE_ROOT
from my_team.project_store import (
    ProjectRecord,
    build_project_task,
    create_project,
    list_projects,
    load_project,
    project_workspace,
    read_project_context,
    record_project_run,
)


if TYPE_CHECKING:
    from my_team.run_team import TeamRunResult


console = Console(highlight=False, soft_wrap=True)
PACKAGE_VERSION = "0.1.2"
INITIAL_CWD_ENV = "OPC_INITIAL_CWD"
COMMANDS = (
    "/help",
    "/paste",
    "/employees",
    "/models",
    "/workflow",
    "/interrupt",
    "/revise",
    "/edit",
    "/projects",
    "/project",
    "/repo",
    "/status",
    "/exit",
    "/quit",
)
PROJECT_SUBCOMMANDS = ("new", "open", "status", "context", "close")
MODEL_SUBCOMMANDS = ("show", "setup", "reset")
PROMPT_KINDS = ("soul", "system")
PRIMARY_MODEL_EMPLOYEES = (
    "olivia",
    "victoria",
    "nora",
    "maya",
    "sophie",
    "ada",
    "devin",
)
REVIEW_MODEL_EMPLOYEES = ("leo", "miles", "tess", "quinn", "iris")
EMPLOYEE_MODEL_NOTES = {
    "olivia": "boss intake and orchestration",
    "victoria": "business judgment",
    "nora": "product specification",
    "maya": "interface and Stitch handoff",
    "leo": "risk review",
    "sophie": "customer success handoff",
    "ada": "technical architecture",
    "miles": "implementation planning",
    "devin": "code implementation",
    "tess": "testing",
    "quinn": "diff review",
    "iris": "boss-facing delivery report",
}
COMMAND_DESCRIPTIONS = {
    "/help": "show commands",
    "/paste": "multi-line request",
    "/employees": "list employees",
    "/models": "show or configure models",
    "/workflow": "show OPC workflow",
    "/interrupt": "revise running task",
    "/revise": "multi-line running revision",
    "/edit": "edit employee prompt",
    "/projects": "list projects",
    "/project": "project context",
    "/repo": "change workspace",
    "/status": "current context",
    "/exit": "leave OPC",
    "/quit": "leave OPC",
}

HELP_TEXT = """
OPC interactive commands:
  /help            Show this help.
  /paste           Enter a multi-line request; finish with /end.
  /employees       List employees and prompt files.
  /models          Show employee model assignments.
  /models setup    Configure models for each employee.
  /models reset    Restore default employee model assignments.
  /workflow        Show the current OPC workflow.
  /interrupt <new request>
                   Interrupt a running team task and restart with the revision.
  /revise          Interrupt a running team task with a multi-line revision.
  /edit <name>     Edit an employee soul prompt.
  /edit <name> system
                   Edit an employee system suffix prompt.
  /projects        List saved projects.
  /project new <name>
                   Create and open a project context.
  /project open <slug-or-name>
                   Restore a project context.
  /project status  Show the active project context.
  /project context Show the active project memory.
  /project close   Leave the active project context.
  /repo <path>     Change the target workspace.
  /status          Show the current workspace.
  /exit            Leave the company.

Anything else is treated as a boss request to Olivia.
""".strip()

RUNNING_HELP_TEXT = """
Team run commands:
  /interrupt <new request>
                   Stop the current run and restart with the new requirement.
  /revise          Stop the current run and enter a multi-line revision.
  /status          Show which employees are working or waiting.
  /cancel          Stop the current run without restarting.
  /wait            Keep waiting.
""".strip()


def rich_enabled() -> bool:
    return sys.stdout.isatty() and os.environ.get("OPC_PLAIN") != "1"


def default_workspace_path(default_repo_path: Path | None = None) -> Path:
    if default_repo_path is not None:
        return default_repo_path.resolve()
    initial_cwd = os.environ.get(INITIAL_CWD_ENV)
    if initial_cwd:
        return Path(initial_cwd).expanduser().resolve()
    return Path.cwd().resolve()


def color_enabled() -> bool:
    return rich_enabled() and "NO_COLOR" not in os.environ


def ansi(text: str, color_code: str) -> str:
    if not color_enabled():
        return text
    return f"\033[{color_code}m{text}\033[0m"


def command_completions(line: str, text: str) -> list[str]:
    stripped_line = line.lstrip()
    if not stripped_line.startswith("/"):
        return []

    trailing_space = stripped_line.endswith(" ")
    parts = stripped_line.split()
    if not parts:
        return [command for command in COMMANDS if command.startswith(text)]

    command = parts[0]
    if len(parts) == 1 and not trailing_space:
        return [candidate for candidate in COMMANDS if candidate.startswith(text)]

    if command == "/edit":
        if (len(parts) == 1 and trailing_space) or (
            len(parts) == 2 and not trailing_space
        ):
            prefix = "" if trailing_space else parts[-1]
            return [
                f"{employee} "
                for employee in EMPLOYEE_NAMES
                if employee.startswith(prefix)
            ]
        if (len(parts) == 2 and trailing_space) or (
            len(parts) == 3 and not trailing_space
        ):
            prefix = "" if trailing_space else parts[-1]
            return [kind for kind in PROMPT_KINDS if kind.startswith(prefix)]

    if command == "/project":
        if (len(parts) == 1 and trailing_space) or (
            len(parts) == 2 and not trailing_space
        ):
            prefix = "" if trailing_space else parts[-1]
            return [
                f"{subcommand} "
                for subcommand in PROJECT_SUBCOMMANDS
                if subcommand.startswith(prefix)
            ]
        subcommand = parts[1]
        if subcommand == "open" and (
            (len(parts) == 2 and trailing_space)
            or (len(parts) == 3 and not trailing_space)
        ):
            prefix = "" if trailing_space else parts[-1]
            return [
                project.slug
                for project in list_projects()
                if project.slug.startswith(prefix)
            ]

    if command == "/models":
        if (len(parts) == 1 and trailing_space) or (
            len(parts) == 2 and not trailing_space
        ):
            prefix = "" if trailing_space else parts[-1]
            return [
                f"{subcommand} "
                for subcommand in MODEL_SUBCOMMANDS
                if subcommand.startswith(prefix)
            ]

    if command == "/repo":
        prefix = "" if trailing_space else parts[-1]
        return directory_completions(prefix)

    return []


def directory_completions(prefix: str) -> list[str]:
    expanded_prefix = Path(prefix).expanduser()
    parent = expanded_prefix.parent if expanded_prefix.parent != Path(".") else Path()
    name_prefix = expanded_prefix.name
    search_root = parent or Path(".")
    completions: list[str] = []
    try:
        candidates = sorted(search_root.iterdir())
    except OSError:
        return completions

    for candidate in candidates:
        if not candidate.name.startswith(name_prefix):
            continue
        if not candidate.is_dir():
            continue
        value = str(candidate)
        if prefix.startswith("~"):
            home = Path.home()
            try:
                value = "~/" + str(candidate.resolve().relative_to(home))
            except ValueError:
                value = str(candidate)
        completions.append(value + "/")
    return completions


def configure_tab_completion() -> None:
    if not sys.stdin.isatty():
        return

    def complete(text: str, state: int) -> str | None:
        matches = command_completions(readline.get_line_buffer(), text)
        if state >= len(matches):
            return None
        return matches[state]

    readline.set_completer(complete)
    readline.parse_and_bind("tab: complete")


class SlashCommandCompleter(Completer):
    def get_completions(self, document: Document, complete_event):
        _ = complete_event
        line = document.text_before_cursor
        stripped_line = line.lstrip()
        if stripped_line.endswith(" "):
            prefix = ""
        else:
            parts = stripped_line.split()
            prefix = parts[-1] if parts else stripped_line

        for candidate in command_completions(stripped_line, prefix):
            yield Completion(
                candidate,
                start_position=-len(prefix),
                display=candidate.strip(),
                display_meta=completion_meta(candidate),
            )


def completion_meta(candidate: str) -> str:
    stripped_candidate = candidate.strip()
    if stripped_candidate in COMMAND_DESCRIPTIONS:
        return COMMAND_DESCRIPTIONS[stripped_candidate]
    if stripped_candidate in EMPLOYEE_NAMES:
        return "employee"
    if stripped_candidate in PROMPT_KINDS:
        return "prompt file"
    if stripped_candidate in PROJECT_SUBCOMMANDS:
        return "project command"
    if stripped_candidate in MODEL_SUBCOMMANDS:
        return "model command"
    if stripped_candidate.endswith("/"):
        return "directory"
    return "project"


def prompt_toolkit_enabled() -> bool:
    return sys.stdin.isatty() and os.environ.get("OPC_PLAIN") != "1"


def create_prompt_session() -> PromptSession[str] | None:
    if not prompt_toolkit_enabled():
        return None
    return PromptSession(
        completer=SlashCommandCompleter(),
        complete_while_typing=True,
        complete_style=CompleteStyle.COLUMN,
    )


def read_command_line(
    prompt_session: PromptSession[str] | None,
    active_project: ProjectRecord | None,
) -> str:
    prompt = input_prompt(active_project)
    if prompt_session is None:
        return input(prompt)
    return prompt_session.prompt(PromptANSI(prompt))


def print_help() -> None:
    if not rich_enabled():
        print(HELP_TEXT)
        return

    table = Table(box=box.SIMPLE_HEAVY, show_header=False, padding=(0, 2))
    table.add_column("Command", style="cyan")
    table.add_column("Meaning", style="white")
    rows = (
        ("/help", "Show commands"),
        ("/paste", "Paste a multi-line request; finish with /end"),
        ("/employees", "List employees and prompt files"),
        ("/models [setup|reset]", "Show or configure employee model assignments"),
        ("/workflow", "Show the current OPC workflow"),
        ("/interrupt <new request>", "Revise a task while the team is running"),
        ("/revise", "Enter a multi-line revision while running"),
        ("/edit <name> [soul|system]", "Open an employee prompt in your editor"),
        ("/projects", "List saved project contexts"),
        ("/project new <name>", "Create and open a project context"),
        ("/project open <slug>", "Restore a project context"),
        ("/project context", "Show active project memory"),
        ("/repo <path>", "Change target workspace"),
        ("/exit", "Leave OPC"),
    )
    for command, description in rows:
        table.add_row(command, description)
    console.print(Panel(table, title="OPC Commands", border_style="cyan"))


def prompt_config_value(
    key: str,
    *,
    current: str = "",
    secret: bool = False,
    default: str = "",
) -> str:
    current_hint = "already set" if current and secret else current
    prompt_parts = [key]
    if current_hint:
        prompt_parts.append(f"[{current_hint}]")
    elif default:
        prompt_parts.append(f"[default: {default}]")
    prompt = " ".join(prompt_parts) + ": "
    raw_value = getpass(prompt) if secret else input(prompt)
    value = raw_value.strip()
    if value:
        return value
    return current or default


def model_config_source(values: dict[str, str], employee: str) -> str:
    return "configured" if values.get(employee_model_env_key(employee)) else "default"


def replace_employee_model_values(
    values: dict[str, str],
    model_values: dict[str, str],
) -> dict[str, str]:
    updated = {key: value for key, value in values.items() if key not in MODEL_ENV_KEYS}
    updated.update(model_values)
    return updated


def print_model_config() -> None:
    load_user_config()
    status = config_status()
    models = effective_employee_models()
    errors = validate_employee_models(models)

    if rich_enabled():
        table = Table(title="Employee Models", box=box.SIMPLE_HEAVY)
        table.add_column("Employee", style="bold cyan")
        table.add_column("Model", style="green")
        table.add_column("Source", style="yellow")
        table.add_column("Role", style="white")
        for employee in EMPLOYEE_NAMES:
            table.add_row(
                employee,
                models[employee],
                model_config_source(status.values, employee),
                EMPLOYEE_MODEL_NOTES[employee],
            )
        console.print(Panel(table, title=str(status.path), border_style="cyan"))
    else:
        print("OPC employee models:")
        for employee in EMPLOYEE_NAMES:
            source = model_config_source(status.values, employee)
            print(f"- {employee}: {models[employee]} ({source})")

    if errors:
        print_error("Invalid model configuration: " + "; ".join(errors))
        print_muted(
            "Run `opc models setup` and keep Devin and Quinn on different models."
        )
    else:
        print_success("Employee model configuration: ready")


def prompt_employee_model_values(
    existing_values: dict[str, str],
) -> dict[str, str] | None:
    current_models = employee_models_from_values(existing_values)
    print()
    print("Employee model configuration:")
    print("1. two-model setup (recommended)")
    print("   Use one strong model for product/build work and one different model")
    print("   for review, test, risk, planning, and final delivery.")
    print("2. custom")
    print("   Choose a model for every employee.")
    print("3. keep")
    print("   Keep the current/default model assignments.")

    while True:
        choice = input("Choose model setup [two/custom/keep] (two): ").strip().lower()
        choice = choice or "two"
        if choice in {"1", "two", "recommended", "balanced"}:
            primary_model = prompt_config_value(
                "Primary/product/build model",
                current=current_models["devin"],
                default=DEFAULT_EMPLOYEE_MODELS["devin"],
            )
            review_model = prompt_config_value(
                "Review/test/fast model",
                current=current_models["quinn"],
                default=DEFAULT_EMPLOYEE_MODELS["quinn"],
            )
            model_values = {
                employee_model_env_key(employee): primary_model
                for employee in PRIMARY_MODEL_EMPLOYEES
            }
            model_values.update(
                {
                    employee_model_env_key(employee): review_model
                    for employee in REVIEW_MODEL_EMPLOYEES
                }
            )
        elif choice in {"2", "custom", "advanced"}:
            model_values = {}
            for employee in EMPLOYEE_NAMES:
                model_values[employee_model_env_key(employee)] = prompt_config_value(
                    f"{employee} model",
                    current=current_models[employee],
                    default=DEFAULT_EMPLOYEE_MODELS[employee],
                )
        elif choice in {"3", "keep", "skip"}:
            return None
        else:
            print_error("Please choose two, custom, or keep.")
            continue

        candidate_models = employee_models_from_values(model_values)
        errors = validate_employee_models(candidate_models)
        if not errors:
            return model_values
        print_error("Invalid model configuration: " + "; ".join(errors))
        print_muted("Devin implements code and Quinn reviews it, so they must differ.")


def run_models_setup() -> int:
    load_user_config()
    existing = config_status().values
    model_values = prompt_employee_model_values(existing)
    if model_values is None:
        print_muted("Employee model configuration unchanged.")
        print_model_config()
        return 0

    path = write_user_config(replace_employee_model_values(existing, model_values))
    load_user_config(override=True)
    print_success(f"Employee model configuration saved: {path}")
    print_model_config()
    return 0


def run_models_reset() -> int:
    load_user_config()
    existing = config_status().values
    path = write_user_config(
        {key: value for key, value in existing.items() if key not in MODEL_ENV_KEYS}
    )
    for key in MODEL_ENV_KEYS:
        os.environ.pop(key, None)
    load_user_config(override=True)
    print_success(f"Employee model configuration reset to defaults: {path}")
    print_model_config()
    return 0


def handle_models_command(command: str) -> int:
    normalized = command.strip().lower()
    if normalized in {"", "show"}:
        print_model_config()
        return 0
    if normalized == "setup":
        return run_models_setup()
    if normalized == "reset":
        return run_models_reset()
    print_error("Usage: opc models [show|setup|reset]")
    return 2


def run_setup() -> int:
    load_user_config()
    existing = config_status().values

    print("OPC setup")
    print(f"Config file: {config_path()}")
    print()
    print("Required LLM configuration:")
    openai_base_url = prompt_config_value(
        "OPENAI_BASE_URL",
        current=existing.get("OPENAI_BASE_URL", ""),
        default="https://api.openai.com/v1",
    )
    openai_api_key = prompt_config_value(
        "OPENAI_API_KEY",
        current=existing.get("OPENAI_API_KEY", ""),
        secret=True,
    )
    print()
    print("Optional Stitch configuration:")
    stitch_api_key = prompt_config_value(
        "STITCH_API_KEY",
        current=existing.get("STITCH_API_KEY", ""),
        secret=True,
    )

    values = dict(existing)
    values.update(
        {
            "OPENAI_BASE_URL": openai_base_url,
            "OPENAI_API_KEY": openai_api_key,
            "STITCH_API_KEY": stitch_api_key,
        }
    )
    model_values = prompt_employee_model_values(values)
    if model_values is not None:
        values = replace_employee_model_values(values, model_values)
    path = write_user_config(values)
    load_user_config(override=True)
    print_success(f"OPC config saved: {path}")
    status = config_status()
    if status.is_ready:
        print_success("LLM configuration is ready. Start with: opc")
        return 0
    print_error("Required configuration is still missing.")
    print_config_status()
    return 1


def print_config_status() -> None:
    load_user_config()
    status = config_status()
    rows: list[tuple[str, str, str]] = []
    for key in (*REQUIRED_ENV_KEYS, *STITCH_ENV_KEYS):
        value = status.values.get(key, "")
        required = "required" if key in REQUIRED_ENV_KEYS else "optional"
        display = redact_secret(value) if "KEY" in key or "TOKEN" in key else value
        rows.append((key, required, display or "(not set)"))

    if rich_enabled():
        table = Table(title="OPC Configuration", box=box.SIMPLE_HEAVY)
        table.add_column("Key", style="cyan")
        table.add_column("Kind", style="yellow")
        table.add_column("Value", style="white")
        for key, kind, value in rows:
            table.add_row(key, kind, value)
        console.print(Panel(table, title=str(status.path), border_style="cyan"))
    else:
        print(f"OPC configuration: {status.path}")
        for key, kind, value in rows:
            print(f"- {key} ({kind}): {value}")

    if status.is_ready:
        print_success("LLM configuration: ready")
        print_muted("Use `opc models` to inspect employee model assignments.")
    else:
        print_error("Missing required keys: " + ", ".join(status.missing_required))
        print_muted("Run `opc setup` or set the missing environment variables.")


def run_doctor() -> int:
    load_user_config()
    status = config_status()
    model_errors = validate_employee_models(effective_employee_models())
    try:
        uv_result = subprocess.run(
            ["uv", "--version"],
            check=False,
            capture_output=True,
            text=True,
        )
        uv_status = uv_result.stdout.strip() if uv_result.returncode == 0 else "missing"
    except FileNotFoundError:
        uv_status = "missing"
        uv_result = None
    checks = [
        ("uv", uv_status),
        (
            "LLM config",
            "ready"
            if status.is_ready
            else "missing " + ", ".join(status.missing_required),
        ),
        (
            "Stitch",
            "configured"
            if any(status.values.get(key) for key in STITCH_ENV_KEYS)
            else "not configured",
        ),
        (
            "Employee models",
            "ready" if not model_errors else "invalid " + "; ".join(model_errors),
        ),
        ("Config file", str(status.path)),
    ]

    if rich_enabled():
        table = Table(title="OPC Doctor", box=box.SIMPLE_HEAVY)
        table.add_column("Check", style="cyan")
        table.add_column("Status", style="white")
        for name, value in checks:
            table.add_row(name, value)
        console.print(table)
    else:
        print("OPC doctor:")
        for name, value in checks:
            print(f"- {name}: {value}")

    if uv_result is None or uv_result.returncode != 0:
        print_error("uv is required. Install it from https://docs.astral.sh/uv/")
        return 1
    if not status.is_ready:
        print_error("Run `opc setup` before starting OPC.")
        return 1
    if model_errors:
        print_error("Run `opc models setup` before starting OPC.")
        return 1
    print_success("OPC is ready.")
    return 0


def warn_if_config_missing() -> None:
    load_user_config()
    status = config_status()
    if status.is_ready:
        return
    print_error("OPC is missing required LLM configuration.")
    print_muted("Run `opc setup` before giving Olivia a task.")


def print_welcome(repo_path: Path) -> None:
    if not rich_enabled():
        print("Welcome to OPC. Olivia is your single entry point.")
        print(f"Target workspace: {repo_path}")
        print(
            "Type /help for commands, /paste for a multi-line request, /exit to leave."
        )
        print()
        return

    title = Text("OPC", style="bold cyan")
    body = Text()
    body.append("Olivia is your single entry point.\n", style="bold white")
    body.append("Target workspace: ", style="dim")
    body.append(str(repo_path), style="green")
    body.append("\n\n")
    body.append("Type ", style="dim")
    body.append("/help", style="cyan")
    body.append(" for commands.\n", style="dim")
    body.append("Press ", style="dim")
    body.append("Tab", style="bold")
    body.append(" to complete commands, employees, and projects.", style="dim")
    console.print(Panel(body, title=title, border_style="cyan", box=box.ROUNDED))


def print_success(message: str) -> None:
    if rich_enabled():
        console.print(Text(message, style="green"))
    else:
        print(message)


def print_error(message: str) -> None:
    if rich_enabled():
        console.print(Text(message, style="red"))
    else:
        print(message)


def print_muted(message: str) -> None:
    if rich_enabled():
        console.print(Text(message, style="dim"))
    else:
        print(message)


def input_prompt(active_project: ProjectRecord | None) -> str:
    if active_project is None:
        return ansi("Olivia", "36;1") + ansi("> ", "2")
    return (
        ansi("Olivia", "36;1")
        + ansi("[", "2")
        + ansi(active_project.slug, "35;1")
        + ansi("]> ", "2")
    )


class TerminalProgress:
    def __init__(self) -> None:
        self._lock = Lock()
        self._employee_states: dict[str, str] = {}

    def __call__(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            display, state = self._parse_employee_event(message)
            if display is not None and state is not None:
                self._employee_states[display.key] = state

            if not rich_enabled():
                print(
                    f"[{timestamp}] {self._plain_progress_message(message, display)}",
                    flush=True,
                )
                status = self._plain_status_line()
                if status:
                    print(f"[{timestamp}] {status}", flush=True)
                return

            style = "white"
            marker = "•"
            lowered = message.lower()
            if message.startswith("Tokens:"):
                style = "magenta"
                marker = "◷"
            elif "failed" in lowered or "blocked" in lowered:
                style = "red"
                marker = "!"
            elif "completed" in lowered or "saved" in lowered or "validated" in lowered:
                style = "green"
                marker = "✓"
            elif "started" in lowered:
                style = "blue"
                marker = "→"
            elif "queued" in lowered:
                style = "yellow"
                marker = "•"
            console.print(
                self._rich_progress_line(timestamp, marker, style, message, display)
            )
            status_line = self._rich_status_line()
            if status_line is not None:
                console.print(status_line)

    def _parse_employee_event(
        self,
        message: str,
    ) -> tuple[EmployeeDisplay | None, str | None]:
        display = self._employee_from_message(message)
        if display is None:
            return None, None

        lowered = message.lower()
        if f"{display.name.lower()} queued:" in lowered:
            return display, "waiting"
        if f"{display.name.lower()} started:" in lowered:
            return display, "working"
        if f"{display.name.lower()} completed:" in lowered:
            return display, "done"
        if f"{display.name.lower()} failed:" in lowered:
            return display, "failed"
        return display, None

    def _employee_from_message(self, message: str) -> EmployeeDisplay | None:
        if message.startswith("Tokens:"):
            parts = message.split(maxsplit=2)
            if len(parts) >= 2:
                return employee_display(parts[1])
            return None

        first_word = message.split(maxsplit=1)[0].rstrip(":")
        return employee_display(first_word)

    def _plain_progress_message(
        self,
        message: str,
        display: EmployeeDisplay | None,
    ) -> str:
        if display is None:
            return message
        if message.startswith("Tokens:"):
            detail = self._message_without_employee_prefix(message, display)
            return f"Tokens: {employee_badge(display.key)} {detail}".rstrip()
        detail = self._message_without_employee_prefix(message, display)
        return f"{employee_badge(display.key)} {detail}".rstrip()

    def _rich_progress_line(
        self,
        timestamp: str,
        marker: str,
        style: str,
        message: str,
        display: EmployeeDisplay | None,
    ) -> Text:
        line = Text()
        line.append(timestamp, style="dim")
        line.append(f" {marker} ", style=style)
        detail = message
        if display is not None:
            detail = self._message_without_employee_prefix(message, display)
            if message.startswith("Tokens:"):
                line.append("Tokens: ", style=style)
            line.append(f"[{display.code}] ", style=f"bold {display.style}")
            line.append(display.name, style=f"bold {display.style}")
            if detail:
                line.append(" ")
        line.append(detail, style=style)
        return line

    def _message_without_employee_prefix(
        self,
        message: str,
        display: EmployeeDisplay,
    ) -> str:
        token_prefix = f"Tokens: {display.name}"
        if message.startswith(token_prefix):
            return message.removeprefix(token_prefix).lstrip()
        if message.startswith(display.name):
            return message.removeprefix(display.name).lstrip()
        return message

    def _plain_status_line(self) -> str:
        if not self._employee_states:
            return ""
        working = self._plain_group("working")
        waiting = self._plain_group("waiting")
        failed = self._plain_group("failed")
        done_count = sum(
            1 for state in self._employee_states.values() if state == "done"
        )
        parts = [
            f"Status: working={working or 'none'}",
            f"waiting={waiting or 'none'}",
            f"done={done_count}",
        ]
        if failed:
            parts.append(f"failed={failed}")
        return " ".join(parts)

    def _plain_group(self, state: str) -> str:
        labels = [
            employee_badge(employee)
            for employee, current_state in self._employee_states.items()
            if current_state == state
        ]
        return ", ".join(labels)

    def _rich_status_line(self) -> Text | None:
        if not self._employee_states:
            return None

        line = Text()
        line.append("   Status ", style="dim")
        self._append_rich_group(line, "Working", "working", "blue")
        line.append("  ")
        self._append_rich_group(line, "Waiting", "waiting", "yellow")
        done_count = sum(
            1 for state in self._employee_states.values() if state == "done"
        )
        line.append("  Done ", style="dim")
        line.append(str(done_count), style="green")
        failed = [
            employee
            for employee, current_state in self._employee_states.items()
            if current_state == "failed"
        ]
        if failed:
            line.append("  Failed ", style="dim")
            for index, employee in enumerate(failed):
                if index:
                    line.append(", ", style="dim")
                self._append_rich_badge(line, employee)
        return line

    def _append_rich_group(
        self,
        line: Text,
        label: str,
        state: str,
        empty_style: str,
    ) -> None:
        line.append(f"{label} ", style="dim")
        employees = [
            employee
            for employee, current_state in self._employee_states.items()
            if current_state == state
        ]
        if not employees:
            line.append("none", style=f"dim {empty_style}")
            return
        for index, employee in enumerate(employees):
            if index:
                line.append(", ", style="dim")
            self._append_rich_badge(line, employee)

    def _append_rich_badge(self, line: Text, employee: str) -> None:
        display = employee_display(employee)
        if display is None:
            line.append(employee, style="white")
            return
        line.append(f"[{display.code}] ", style=f"bold {display.style}")
        line.append(display.name, style=display.style)

    def print_current_status(self) -> None:
        with self._lock:
            if rich_enabled():
                status = self._rich_status_line()
                if status is None:
                    print_muted("No employee activity yet.")
                else:
                    console.print(status)
                return

            status = self._plain_status_line()
            print(status or "No employee activity yet.")


@dataclass(slots=True)
class TeamRunCLIOutcome:
    result: TeamRunResult | None = None
    revision: str | None = None
    cancelled: bool = False


class RunningTeamTask:
    def __init__(
        self,
        *,
        repo_path: Path,
        task: str,
        progress: TerminalProgress,
        reuse_workspace: bool,
    ) -> None:
        from my_team.run_team import TeamRunControl

        self.repo_path = repo_path
        self.task = task
        self.progress = progress
        self.reuse_workspace = reuse_workspace
        self.control = TeamRunControl()
        self.done = ThreadEvent()
        self.result: TeamRunResult | None = None
        self.error: BaseException | None = None
        self.thread = Thread(target=self._run, name="opc-team-run", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def interrupt(self, reason: str) -> None:
        self.control.interrupt(reason)

    def join(self) -> None:
        self.thread.join()

    def _run(self) -> None:
        from my_team.run_team import TeamRunInterrupted, run_team_task

        try:
            self.result = run_team_task(
                self.repo_path,
                self.task,
                progress=self.progress,
                reuse_workspace=self.reuse_workspace,
                control=self.control,
            )
        except TeamRunInterrupted:
            pass
        except BaseException as exc:
            self.error = exc
        finally:
            self.done.set()


def print_running_help() -> None:
    if rich_enabled():
        table = Table(box=box.SIMPLE_HEAVY, show_header=False, padding=(0, 2))
        table.add_column("Command", style="cyan")
        table.add_column("Meaning", style="white")
        rows = (
            ("/interrupt <new request>", "Stop and restart with the new requirement"),
            ("/revise", "Enter a multi-line replacement requirement"),
            ("/status", "Show employees working or waiting"),
            ("/cancel", "Stop the current run without restarting"),
            ("/wait", "Keep waiting"),
        )
        for command, description in rows:
            table.add_row(command, description)
        console.print(Panel(table, title="Running Commands", border_style="yellow"))
        return

    print(RUNNING_HELP_TEXT)


def build_interrupted_task(original_task: str, revision: str) -> str:
    return f"""
老板在团队执行过程中打断了当前任务，并更新了要求。

原始需求：
{original_task}

老板新的要求 / 修正：
{revision}

执行规则：
- 以老板新的要求 / 修正为准。
- 如果新要求与原始需求冲突，以新要求覆盖原始需求。
- 如果新要求只是补充约束，则保留原始需求中不冲突的部分。
- 不要继续执行已经被新要求否定的旧方向。
""".strip()


def read_ready_running_command() -> str | None:
    if not sys.stdin.isatty():
        return None
    ready, _, _ = select.select([sys.stdin], [], [], 0)
    if not ready:
        return None
    return sys.stdin.readline().strip()


def read_single_line_revision() -> str | None:
    try:
        revision = input(ansi("New requirement> ", "33")).strip()
    except EOFError:
        print()
        return None
    if not revision:
        return None
    if revision == "/revise":
        return read_multiline_request()
    return revision


def handle_running_command(
    command: str,
    session: RunningTeamTask,
    progress: TerminalProgress,
) -> TeamRunCLIOutcome | None:
    if not command or command == "/wait":
        return None

    if command == "/help":
        print_running_help()
        return None

    if command == "/status":
        progress.print_current_status()
        return None

    if command == "/cancel":
        print_error("Boss cancelled the current run. Stopping the team...")
        session.interrupt("Boss cancelled the current run.")
        session.join()
        return TeamRunCLIOutcome(cancelled=True)

    if command.startswith("/interrupt"):
        revision = command.removeprefix("/interrupt").strip()
        if not revision:
            revision = read_single_line_revision() or ""
        if not revision:
            print_error("No revised requirement captured; the team keeps running.")
            return None
        print_error("Boss interrupted the run. Stopping the team...")
        session.interrupt("Boss revised the requirement during the run.")
        session.join()
        return TeamRunCLIOutcome(revision=revision)

    if command == "/revise":
        revision = read_multiline_request()
        if not revision:
            print_error("No revised requirement captured; the team keeps running.")
            return None
        print_error("Boss interrupted the run. Stopping the team...")
        session.interrupt("Boss revised the requirement during the run.")
        session.join()
        return TeamRunCLIOutcome(revision=revision)

    print_error("Unknown running command. Type /help for running commands.")
    return None


def wait_for_team_run(
    *,
    repo_path: Path,
    task: str,
    progress: TerminalProgress,
    reuse_workspace: bool,
) -> TeamRunCLIOutcome:
    session = RunningTeamTask(
        repo_path=repo_path,
        task=task,
        progress=progress,
        reuse_workspace=reuse_workspace,
    )
    session.start()
    print_muted(
        "Team is running. Type /interrupt <new request>, /revise, /status, or /cancel."
    )

    try:
        if sys.stdin.isatty():
            print(ansi("OPC running> ", "2"), end="", flush=True)
        while not session.done.wait(0.2):
            command = read_ready_running_command()
            if command is None:
                continue
            outcome = handle_running_command(command, session, progress)
            if outcome is not None:
                return outcome
            if sys.stdin.isatty():
                print(ansi("OPC running> ", "2"), end="", flush=True)
    except KeyboardInterrupt:
        print()
        print_error("Boss interrupted the team run.")
        revision = read_single_line_revision()
        if revision:
            session.interrupt("Boss revised the requirement during the run.")
            session.join()
            return TeamRunCLIOutcome(revision=revision)
        session.interrupt("Boss cancelled the current run.")
        session.join()
        return TeamRunCLIOutcome(cancelled=True)

    session.join()
    if session.error is not None:
        raise session.error
    if session.result is None:
        return TeamRunCLIOutcome(cancelled=True)
    return TeamRunCLIOutcome(result=session.result)


def employee_prompt_path(employee: str, prompt_kind: str) -> Path:
    normalized_employee = employee.strip().lower()
    if normalized_employee not in EMPLOYEE_NAMES:
        known = ", ".join(EMPLOYEE_NAMES)
        raise ValueError(f"Unknown employee {employee!r}. Known employees: {known}")

    normalized_kind = prompt_kind.strip().lower()
    filenames = {
        "soul": "soul.md",
        "prompt": "soul.md",
        "system": "system_suffix.md",
        "suffix": "system_suffix.md",
        "system_suffix": "system_suffix.md",
    }
    filename = filenames.get(normalized_kind)
    if filename is None:
        raise ValueError("Prompt kind must be soul or system.")

    return PROFILE_ROOT / normalized_employee / filename


def print_employee_list() -> None:
    models = effective_employee_models()
    if rich_enabled():
        table = Table(title="OPC Employees", box=box.SIMPLE_HEAVY)
        table.add_column("Name", style="bold cyan")
        table.add_column("Model", style="yellow")
        table.add_column("Soul Prompt", style="green")
        table.add_column("System Suffix", style="magenta")
        for employee in EMPLOYEE_NAMES:
            table.add_row(
                employee,
                models[employee],
                str(employee_prompt_path(employee, "soul")),
                str(employee_prompt_path(employee, "system")),
            )
        console.print(table)
        print_muted("Edit with: /edit <employee> [soul|system]")
        return

    print("Current OPC employees:")
    for employee in EMPLOYEE_NAMES:
        soul_path = employee_prompt_path(employee, "soul")
        system_path = employee_prompt_path(employee, "system")
        print(f"- {employee}")
        print(f"  model: {models[employee]}")
        print(f"  soul: {soul_path}")
        print(f"  system: {system_path}")
    print()
    print("Edit with: /edit <employee> [soul|system]")
    print("Models: /models setup")


def print_workflow() -> None:
    if not rich_enabled():
        print("OPC workflow:")
        print("1. Boss -> Olivia: natural-language request intake.")
        print("2. Olivia -> Victoria: business fit and scope guardrails.")
        print("3. Victoria -> Nora: proposal and OpenSpec-style requirements.")
        print(
            "4. Nora -> parallel specialists: spec, interface, risk, "
            "and customer handoff."
        )
        print("5. Ada + Miles: technical design and executable task plan.")
        print("6. Devin: implementation in the target workspace.")
        print("7. Tess + Quinn: tests and diff review quality gate.")
        print("8. Blocking issues -> Devin fix loop -> Tess + Quinn again.")
        print("9. Iris -> Boss-facing delivery report and demo guidance.")
        print()
        print("Runtime model: each employee owns a task queue and works in its thread.")
        return

    flow = Tree("[bold cyan]Boss[/bold cyan] gives one natural request to Olivia")
    olivia = flow.add(
        "[bold cyan]Olivia[/bold cyan] - executive assistant and single entry point"
    )
    strategy = olivia.add("[bold yellow]Business and product framing[/bold yellow]")
    strategy.add("[yellow]Victoria[/yellow] - business fit, value, scope guardrails")
    nora = strategy.add(
        "[yellow]Nora[/yellow] - proposal, capabilities, OpenSpec delta"
    )
    specialists = nora.add("[bold magenta]Parallel specialist lanes[/bold magenta]")
    specialists.add("[magenta]Maya[/magenta] - interface contract and Stitch handoff")
    specialists.add("[magenta]Leo[/magenta] - risk, safeguards, approval gate")
    specialists.add("[magenta]Sophie[/magenta] - customer demo and adoption handoff")
    planning = flow.add("[bold blue]Delivery planning[/bold blue]")
    planning.add("[blue]Ada[/blue] - technical design and implementation boundaries")
    planning.add("[blue]Miles[/blue] - task plan, dependencies, verification map")
    build = flow.add("[bold green]Build[/bold green]")
    build.add("[green]Devin[/green] - only employee allowed to edit code")
    quality = flow.add("[bold red]Quality gate[/bold red]")
    quality.add("[red]Tess[/red] - tests, demo run, pass/fail recommendation")
    quality.add("[red]Quinn[/red] - constrained diff review and merge decision")
    quality.add("[red]Blocking issue[/red] -> Devin fix loop -> quality gate")
    release = flow.add("[bold cyan]Boss-facing delivery[/bold cyan]")
    release.add("[cyan]Iris[/cyan] - actual result, fit, validation, next step")

    lanes = Table(box=box.SIMPLE_HEAVY, show_header=True, expand=True)
    lanes.add_column("Phase", style="bold cyan", no_wrap=True)
    lanes.add_column("Owner", style="white", no_wrap=True)
    lanes.add_column("Decision / Output", style="green")
    lanes.add_row("Intake", "Olivia", "Internal brief from the boss request")
    lanes.add_row("Business", "Victoria", "Target user, value, metrics, guardrails")
    lanes.add_row("Spec", "Nora", "Proposal plus verifiable delta requirements")
    lanes.add_row("Experience", "Maya", "UI need decision, states, design handoff")
    lanes.add_row("Risk", "Leo", "Must-not-do rules and required safeguards")
    lanes.add_row("Handoff", "Sophie", "Demo path and customer-facing explanation")
    lanes.add_row("Design", "Ada", "Minimal technical design and validation path")
    lanes.add_row("Plan", "Miles", "Small task list mapped to requirements")
    lanes.add_row("Build", "Devin", "Working implementation in the workspace")
    lanes.add_row("Quality", "Tess + Quinn", "Test result plus constrained review")
    lanes.add_row("Delivery", "Iris", "Boss-facing report, limits, next action")

    notes = Text()
    notes.append("Runtime: ", style="dim")
    notes.append("actor model", style="bold")
    notes.append(
        " - every employee has an independent task queue; collaboration happens "
        "by submitting work to another employee's queue.\n",
        style="dim",
    )
    notes.append("Fix loop: ", style="dim")
    notes.append(
        "blocking test or review findings go back to Devin, then through Tess "
        "and Quinn again.",
        style="dim",
    )

    console.print(
        Panel(
            Group(flow, "", lanes, "", notes),
            title="OPC Workflow",
            border_style="cyan",
            box=box.ROUNDED,
        )
    )


def editor_command() -> list[str]:
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
    return shlex.split(editor)


def open_prompt_file(employee: str, prompt_kind: str = "soul") -> int:
    path = employee_prompt_path(employee, prompt_kind)
    command = [*editor_command(), str(path)]
    return subprocess.run(command, check=False).returncode


def print_project_list() -> None:
    projects = list_projects()
    if not projects:
        print_muted("No saved OPC projects.")
        print_muted("Create one with: /project new <name>")
        return

    if rich_enabled():
        table = Table(title="Saved OPC Projects", box=box.SIMPLE_HEAVY)
        table.add_column("Slug", style="bold cyan")
        table.add_column("Name", style="white")
        table.add_column("Runs", justify="right", style="yellow")
        table.add_column("Workspace", style="green")
        table.add_column("Updated", style="dim")
        for project in projects:
            workspace = project.active_workspace or project.base_repo_path
            table.add_row(
                project.slug,
                project.name,
                str(len(project.runs)),
                workspace,
                project.updated_at,
            )
        console.print(table)
        return

    print("Saved OPC projects:")
    for project in projects:
        workspace = project.active_workspace or project.base_repo_path
        print(f"- {project.slug}: {project.name}")
        print(f"  workspace: {workspace}")
        print(f"  runs: {len(project.runs)}")
        print(f"  updated: {project.updated_at}")


def print_project_status(project: ProjectRecord | None, repo_path: Path) -> None:
    if project is None:
        if rich_enabled():
            console.print(
                Panel(
                    f"[dim]Active project:[/dim] [yellow](none)[/yellow]\n"
                    f"[dim]Target workspace:[/dim] [green]{repo_path}[/green]",
                    title="Context",
                    border_style="yellow",
                )
            )
        else:
            print("Active project: (none)")
            print(f"Target workspace: {repo_path}")
        return

    if rich_enabled():
        table = Table.grid(padding=(0, 1))
        table.add_column(style="dim")
        table.add_column()
        table.add_row("Active project", f"{project.name} ({project.slug})")
        table.add_row("Base workspace", project.base_repo_path)
        table.add_row("Current workspace", str(project_workspace(project)))
        table.add_row("Runs", str(len(project.runs)))
        table.add_row("Updated", project.updated_at)
        console.print(Panel(table, title="Project Context", border_style="cyan"))
        return

    print(f"Active project: {project.name} ({project.slug})")
    print(f"Base workspace: {project.base_repo_path}")
    print(f"Current project workspace: {project_workspace(project)}")
    print(f"Runs: {len(project.runs)}")
    print(f"Updated: {project.updated_at}")


def read_multiline_request() -> str:
    print_muted("Paste your request. Finish with a single /end line.")
    lines: list[str] = []
    while True:
        try:
            line = input(ansi("... ", "2"))
        except EOFError:
            print()
            break
        if line.strip() == "/end":
            break
        lines.append(line)
    return "\n".join(lines).strip()


def print_result(result: TeamRunResult) -> None:
    print()
    if rich_enabled():
        console.print(Markdown(result.final_report))
    else:
        print(result.final_report)
    print()
    if rich_enabled():
        table = Table.grid(padding=(0, 1))
        table.add_column(style="dim")
        table.add_column(style="green")
        table.add_row("Product workspace", str(result.workspace))
        table.add_row("Run records", str(result.run_dir))
        table.add_row("Spec artifacts", str(result.change_dir))
        console.print(Panel(table, title="Internal Records", border_style="dim"))
    else:
        print("Internal records:")
        print(f"- Product workspace: {result.workspace}")
        print(f"- Run records: {result.run_dir}")
        print(f"- Spec artifacts: {result.change_dir}")
    print()


def run_interactive(default_repo_path: Path | None = None) -> int:
    os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")

    load_user_config()
    prompt_session = create_prompt_session()
    if prompt_session is None:
        configure_tab_completion()
    repo_path = default_workspace_path(default_repo_path)
    active_project: ProjectRecord | None = None

    print_welcome(repo_path)
    warn_if_config_missing()

    while True:
        try:
            raw_message = read_command_line(prompt_session, active_project)
        except EOFError:
            print()
            return 0

        message = raw_message.strip()
        if not message:
            continue

        if message in {"/exit", "/quit"}:
            print_success("Leaving OPC.")
            return 0

        if message == "/help":
            print_help()
            continue

        if message == "/status":
            print_project_status(active_project, repo_path)
            continue

        if message == "/projects":
            print_project_list()
            continue

        if message.startswith("/project "):
            command = message.removeprefix("/project ").strip()

            if command.startswith("new "):
                name = command.removeprefix("new ").strip()
                if not name:
                    print_error("Usage: /project new <name>")
                    continue
                active_project = create_project(name, repo_path)
                print_success(
                    f"Project created and opened: "
                    f"{active_project.name} ({active_project.slug})"
                )
                continue

            if command.startswith("open "):
                query = command.removeprefix("open ").strip()
                if not query:
                    print_error("Usage: /project open <slug-or-name>")
                    continue
                try:
                    active_project = load_project(query)
                except ValueError as exc:
                    print_error(str(exc))
                    continue
                repo_path = project_workspace(active_project)
                print_success(
                    f"Project restored: {active_project.name} ({active_project.slug})"
                )
                print_muted(f"Current project workspace: {repo_path}")
                continue

            if command == "status":
                print_project_status(active_project, repo_path)
                continue

            if command == "context":
                if active_project is None:
                    print_error(
                        "No active project. Use /project open or /project new first."
                    )
                    continue
                context = (
                    read_project_context(active_project) or "(empty project context)"
                )
                if rich_enabled():
                    console.print(Panel(Markdown(context), title="Project Memory"))
                else:
                    print(context)
                continue

            if command == "close":
                active_project = None
                print_success(
                    "Project context closed. New requests will be one-off tasks."
                )
                continue

            print_error("Usage: /project new|open|status|context|close")
            continue

        if message == "/employees":
            print_employee_list()
            continue

        if message == "/models":
            print_model_config()
            continue

        if message.startswith("/models "):
            handle_models_command(message.removeprefix("/models "))
            continue

        if message == "/workflow":
            print_workflow()
            continue

        if message.startswith("/edit "):
            parts = message.split()
            if len(parts) not in {2, 3}:
                print_error("Usage: /edit <employee> [soul|system]")
                continue
            prompt_kind = parts[2] if len(parts) == 3 else "soul"
            try:
                return_code = open_prompt_file(parts[1], prompt_kind)
            except ValueError as exc:
                print_error(str(exc))
                continue
            if return_code != 0:
                print_error(f"Editor exited with status {return_code}.")
            continue

        if message.startswith("/repo "):
            candidate = Path(message.removeprefix("/repo ").strip()).expanduser()
            if not candidate.exists():
                print_error(f"Workspace does not exist: {candidate}")
                continue
            repo_path = candidate.resolve()
            active_project = None
            print_success(f"Target workspace changed to: {repo_path}")
            continue

        if message == "/paste":
            message = read_multiline_request()
            if not message:
                print_error("No request captured.")
                continue

        if message.startswith("/interrupt") or message == "/revise":
            print_error("That command is only available while the team is running.")
            continue

        pending_message = message
        while pending_message:
            print()
            print_success("Olivia received the request. The team is starting now.")
            progress = TerminalProgress()
            try:
                if active_project is None:
                    outcome = wait_for_team_run(
                        repo_path=repo_path,
                        task=pending_message,
                        progress=progress,
                        reuse_workspace=False,
                    )
                else:
                    project_task = build_project_task(active_project, pending_message)
                    outcome = wait_for_team_run(
                        repo_path=project_workspace(active_project),
                        task=project_task,
                        progress=progress,
                        reuse_workspace=active_project.active_workspace is not None,
                    )
            except Exception as exc:
                print()
                print_error(f"OPC run failed: {exc}")
                print_muted("You can revise the request and send it to Olivia again.")
                break

            if outcome.revision:
                pending_message = build_interrupted_task(
                    pending_message,
                    outcome.revision,
                )
                print_success("Olivia received the revised request. Restarting team.")
                continue

            if outcome.cancelled:
                print_muted("The current run was stopped.")
                break

            if outcome.result is None:
                print_error("OPC run finished without a result.")
                break

            result = outcome.result
            if active_project is not None:
                active_project = record_project_run(
                    active_project,
                    boss_message=pending_message,
                    result=result,
                )
                repo_path = project_workspace(active_project)

            print_result(result)
            break


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return run_interactive(None)

    command = args[0]
    if command in {"--version", "-V", "version"}:
        print(PACKAGE_VERSION)
        return 0

    if command in {"--help", "-h", "help"}:
        print(
            "Usage: opc [workspace]\n"
            "       opc setup\n"
            "       opc config\n"
            "       opc models [show|setup|reset]\n"
            "       opc doctor\n"
            "       opc --version"
        )
        return 0

    if command == "setup":
        if len(args) != 1:
            print("Usage: opc setup")
            return 2
        return run_setup()

    if command == "config":
        if len(args) == 2 and args[1] == "path":
            print(config_path())
            return 0
        if len(args) != 1:
            print("Usage: opc config [path]")
            return 2
        print_config_status()
        return 0

    if command == "models":
        if len(args) > 2:
            print("Usage: opc models [show|setup|reset]")
            return 2
        return handle_models_command(args[1] if len(args) == 2 else "show")

    if command == "doctor":
        if len(args) != 1:
            print("Usage: opc doctor")
            return 2
        return run_doctor()

    if len(args) > 1:
        print("Usage: opc [workspace]")
        return 2

    repo_path = Path(command).expanduser()
    return run_interactive(repo_path)


if __name__ == "__main__":
    raise SystemExit(main())
