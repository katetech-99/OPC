import json
import shlex
import sys
from pathlib import Path
from typing import NoReturn, cast


REVIEWER_COMMANDS = {
    "pwd",
    "git status --short",
    "git status --short --untracked-files=all",
    "git --no-pager diff",
    "git --no-pager diff --stat",
    "git --no-pager diff --name-only",
}
FORBIDDEN_PATH_PARTS = (
    "my_team/runs",
    "artifacts/my_team/runs",
    "base_state.json",
    ".eventlog.lock",
)
SHELL_CONTROL_MARKERS = ("|", ";", ">", "<", "`", "$(", "&&", "||")


def allow() -> None:
    print(json.dumps({"decision": "allow"}))


def deny(reason: str) -> NoReturn:
    print(json.dumps({"decision": "deny", "reason": reason}))
    print(reason, file=sys.stderr)
    raise SystemExit(2)


def parse_command(command: str, working_dir: str | None) -> list[str]:
    try:
        parts = shlex.split(command.strip())
    except ValueError:
        deny("Employee terminal guard could not parse the command.")

    if len(parts) >= 4 and parts[0] == "cd" and parts[2] == "&&" and working_dir:
        target_dir = Path(parts[1]).expanduser().resolve()
        if target_dir == Path(working_dir).resolve():
            return parts[3:]

    return parts


def has_forbidden_path(parts: list[str]) -> bool:
    return any(
        forbidden in part for part in parts for forbidden in FORBIDDEN_PATH_PARTS
    )


def has_external_absolute_path(parts: list[str], working_dir: str | None) -> bool:
    if not working_dir:
        return False

    workspace = Path(working_dir).resolve()
    for part in parts[1:]:
        path = Path(part).expanduser()
        if not path.is_absolute():
            continue
        try:
            path.resolve().relative_to(workspace)
        except ValueError:
            return True
    return False


def has_shell_control(parts: list[str]) -> bool:
    command_text = " ".join(parts)
    return any(marker in command_text for marker in SHELL_CONTROL_MARKERS)


def is_safe_find(parts: list[str], max_depth: int) -> bool:
    if not parts or parts[0] != "find" or "-delete" in parts:
        return False
    if "-exec" in parts or "-execdir" in parts:
        return False
    if len(parts) < 4 or "-maxdepth" not in parts:
        return False
    start_path = Path(parts[1])
    if start_path.is_absolute() or ".." in start_path.parts:
        return False

    depth_index = parts.index("-maxdepth") + 1
    if depth_index >= len(parts):
        return False
    try:
        depth = int(parts[depth_index])
    except ValueError:
        return False
    if depth < 0 or depth > max_depth:
        return False
    return "-type" in parts and "f" in parts


def is_sed_print_command(parts: list[str]) -> bool:
    if parts[0] != "sed" or "-i" in parts or "-n" not in parts:
        return False
    script_index = parts.index("-n") + 1
    if script_index >= len(parts):
        return False
    script = parts[script_index]
    return bool(script) and all(char in "0123456789,$p" for char in script)


def is_readonly_command(
    parts: list[str],
    *,
    allow_find: bool,
    allow_cat: bool,
) -> bool:
    if not parts:
        return False
    if parts in (
        ["pwd"],
        ["git", "status", "--short"],
        ["git", "status", "--short", "--untracked-files=all"],
        ["git", "--no-pager", "diff"],
        ["git", "--no-pager", "diff", "--stat"],
        ["git", "--no-pager", "diff", "--name-only"],
        ["git", "rev-parse", "--show-toplevel"],
        ["git", "ls-files"],
    ):
        return True
    if len(parts) >= 3 and parts[:3] == ["git", "--no-pager", "diff"]:
        return True
    if allow_find and is_safe_find(parts, max_depth=2):
        return True
    if parts[0] == "ls":
        return not any(part.startswith("-") and "R" in part for part in parts[1:])
    if allow_cat and parts[0] == "cat":
        return True
    if parts[0] in {"head", "tail", "wc"}:
        return True
    if is_sed_print_command(parts):
        return True
    if parts[0] == "rg":
        return True
    return False


def is_relative_python_file(part: str) -> bool:
    path = Path(part)
    return not path.is_absolute() and ".." not in path.parts and path.suffix == ".py"


def is_python_script_command(parts: list[str]) -> bool:
    if len(parts) < 2:
        return False
    if parts[0] not in {"python", "python3"}:
        return False
    if parts[1] == "-c":
        return False
    if parts[1:3] == ["-m", "py_compile"]:
        return len(parts) > 3 and all(
            is_relative_python_file(part) for part in parts[3:]
        )
    return is_relative_python_file(parts[1])


def is_safe_mkdir(parts: list[str]) -> bool:
    if parts[0] != "mkdir" or len(parts) < 2:
        return False
    paths = parts[1:]
    if paths and paths[0] == "-p":
        paths = paths[1:]
    if not paths:
        return False
    for part in paths:
        path = Path(part)
        if path.is_absolute() or ".." in path.parts:
            return False
    return True


def is_test_command(parts: list[str]) -> bool:
    if not parts:
        return False
    if parts[0] == "pytest":
        return True
    if len(parts) >= 3 and parts[:3] in (
        ["python", "-m", "pytest"],
        ["python3", "-m", "pytest"],
        ["uv", "run", "pytest"],
    ):
        return True
    if is_python_script_command(parts):
        return True
    if len(parts) >= 4 and parts[:2] == ["uv", "run"]:
        return is_python_script_command(parts[2:])
    if len(parts) >= 4 and parts[:4] == ["uv", "run", "pre-commit", "run"]:
        return True
    if len(parts) == 2 and parts[0] == "make" and parts[1] in {"test", "check"}:
        return True
    if parts in (
        ["npm", "test"],
        ["pnpm", "test"],
        ["yarn", "test"],
        ["cargo", "test"],
        ["go", "test"],
    ):
        return True
    if len(parts) >= 3 and parts[:3] in (
        ["npm", "run", "test"],
        ["pnpm", "run", "test"],
        ["yarn", "run", "test"],
    ):
        return True
    return False


def is_allowed(role: str, parts: list[str]) -> bool:
    normalized = " ".join(parts)
    if role == "reviewer":
        return normalized in REVIEWER_COMMANDS or is_safe_find(parts, max_depth=2)
    if role == "developer":
        return (
            is_readonly_command(
                parts,
                allow_find=True,
                allow_cat=False,
            )
            or is_test_command(parts)
            or is_safe_mkdir(parts)
        )
    if role == "architect":
        return is_readonly_command(parts, allow_find=True, allow_cat=False)
    if role == "tester":
        return is_readonly_command(
            parts,
            allow_find=False,
            allow_cat=False,
        ) or is_test_command(parts)
    return False


def normalize_git_workspace_command(
    parts: list[str], working_dir: str | None
) -> list[str]:
    if len(parts) < 4 or parts[:2] != ["git", "-C"] or working_dir is None:
        return parts

    workspace = Path(working_dir).resolve()
    target_path = Path(parts[2]).expanduser()
    target_dir = (
        target_path.resolve()
        if target_path.is_absolute()
        else (workspace / target_path).resolve()
    )
    if target_dir != workspace:
        return parts
    return ["git", *parts[3:]]


def main() -> None:
    role = sys.argv[1] if len(sys.argv) > 1 else ""
    event_raw: object = json.load(sys.stdin)
    if not isinstance(event_raw, dict):
        deny("Employee terminal guard expects a JSON object.")
    event = cast(dict[str, object], event_raw)
    tool_input_raw = event.get("tool_input")
    tool_input = (
        cast(dict[str, object], tool_input_raw)
        if isinstance(tool_input_raw, dict)
        else {}
    )
    command_raw = tool_input.get("command")
    if not isinstance(command_raw, str):
        deny("Employee terminal guard only allows explicit command strings.")

    working_dir_raw = event.get("working_dir")
    working_dir = working_dir_raw if isinstance(working_dir_raw, str) else None
    parts = parse_command(command_raw, working_dir)
    if not parts:
        deny("Employee terminal guard does not allow empty commands.")
    if has_forbidden_path(parts):
        deny("Employees may not read team run logs or OpenHands event logs.")
    if has_shell_control(parts):
        deny("Employees may only run one simple command at a time.")
    if has_external_absolute_path(parts, working_dir):
        deny("Employees may not read outside the target workspace.")
    parts = normalize_git_workspace_command(parts, working_dir)
    if not is_allowed(role, parts):
        deny(f"{role or 'employee'} is not allowed to run this command.")

    allow()


if __name__ == "__main__":
    main()
