from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from my_team import cli, config, project_store
from my_team.employees.prompt_loader import EMPLOYEE_NAMES, PROFILE_ROOT


def test_cli_main_enters_interactive_mode_with_repo_path(monkeypatch, tmp_path):
    called: list[Path] = []

    def fake_run_interactive(repo_path: Path) -> int:
        called.append(repo_path)
        return 0

    monkeypatch.setattr(cli, "run_interactive", fake_run_interactive)

    assert cli.main([str(tmp_path)]) == 0
    assert called == [tmp_path]


def test_default_workspace_path_uses_launcher_initial_cwd(monkeypatch, tmp_path):
    monkeypatch.setenv(cli.INITIAL_CWD_ENV, str(tmp_path))

    assert cli.default_workspace_path() == tmp_path.resolve()


def test_default_workspace_path_prefers_explicit_workspace(monkeypatch, tmp_path):
    explicit_workspace = tmp_path / "explicit"
    explicit_workspace.mkdir()
    monkeypatch.setenv(cli.INITIAL_CWD_ENV, str(tmp_path / "launcher"))

    assert (
        cli.default_workspace_path(explicit_workspace) == explicit_workspace.resolve()
    )


def test_cli_main_rejects_extra_arguments(capsys):
    assert cli.main(["one", "two"]) == 2

    captured = capsys.readouterr()
    assert "Usage: opc [workspace]" in captured.out


def test_cli_main_prints_version(capsys):
    assert cli.main(["--version"]) == 0

    captured = capsys.readouterr()
    assert cli.PACKAGE_VERSION in captured.out


def test_cli_config_path_uses_config_dir(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("OPC_CONFIG_DIR", str(tmp_path))

    assert cli.main(["config", "path"]) == 0

    captured = capsys.readouterr()
    assert str(tmp_path / "config.env") in captured.out


def test_run_setup_writes_required_config(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("OPC_CONFIG_DIR", str(tmp_path))
    for key in config.CONFIG_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)

    inputs = iter(["https://llm.example/v1", "keep"])
    secrets = iter(["llm-key", "stitch-key"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(inputs))
    monkeypatch.setattr(cli, "getpass", lambda prompt: next(secrets))

    assert cli.run_setup() == 0

    content = (tmp_path / "config.env").read_text(encoding="utf-8")
    assert "OPENAI_BASE_URL=https://llm.example/v1" in content
    assert "OPENAI_API_KEY=llm-key" in content
    assert "STITCH_API_KEY=stitch-key" in content
    assert "OPC config saved" in capsys.readouterr().out


def test_run_models_setup_writes_two_model_employee_assignments(
    monkeypatch,
    tmp_path,
    capsys,
):
    monkeypatch.setenv("OPC_CONFIG_DIR", str(tmp_path))
    for key in config.CONFIG_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    config.write_user_config(
        {
            "OPENAI_BASE_URL": "https://llm.example/v1",
            "OPENAI_API_KEY": "llm-key",
        }
    )

    inputs = iter(["two", "openai/qwen-latest", "openai/deepseek-medium"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(inputs))

    assert cli.run_models_setup() == 0

    content = (tmp_path / "config.env").read_text(encoding="utf-8")
    assert "OPC_MODEL_OLIVIA=openai/qwen-latest" in content
    assert "OPC_MODEL_DEVIN=openai/qwen-latest" in content
    assert "OPC_MODEL_TESS=openai/deepseek-medium" in content
    assert "OPC_MODEL_QUINN=openai/deepseek-medium" in content
    assert "Employee model configuration saved" in capsys.readouterr().out


def test_terminal_progress_prints_timestamped_message(capsys):
    progress = cli.TerminalProgress()

    progress("Olivia queued: Prepare boss brief")

    captured = capsys.readouterr()
    assert "[OL] Olivia" in captured.out
    assert "Olivia queued: Prepare boss brief" in captured.out
    assert "Status: working=none waiting=[OL] Olivia done=0" in captured.out
    assert captured.out.startswith("[")


def test_terminal_progress_tracks_working_and_waiting_employees(capsys):
    progress = cli.TerminalProgress()

    progress("Olivia queued: Prepare boss brief")
    progress("Olivia started: Prepare boss brief")
    progress("Victoria queued: Assess business fit")
    progress("Olivia completed: Prepare boss brief")

    captured = capsys.readouterr()
    assert "[OL] Olivia started: Prepare boss brief" in captured.out
    assert "[VI] Victoria queued: Assess business fit" in captured.out
    assert "Status: working=[OL] Olivia waiting=none done=0" in captured.out
    assert "Status: working=[OL] Olivia waiting=[VI] Victoria done=0" in captured.out
    assert "Status: working=none waiting=[VI] Victoria done=1" in captured.out


def test_command_completions_include_commands_employees_and_prompt_kinds():
    assert "/employees" in cli.command_completions("/emp", "/emp")
    assert "/workflow" in cli.command_completions("/wor", "/wor")
    assert "/models" in cli.command_completions("/mod", "/mod")
    assert "/interrupt" in cli.command_completions("/int", "/int")
    assert "/revise" in cli.command_completions("/rev", "/rev")
    assert "olivia " in cli.command_completions("/edit o", "o")
    assert "system" in cli.command_completions("/edit olivia s", "s")
    assert "open " in cli.command_completions("/project o", "o")
    assert "setup " in cli.command_completions("/models s", "s")


def test_command_completions_include_project_slugs(monkeypatch, tmp_path):
    monkeypatch.setattr(project_store, "PROJECTS_DIR", tmp_path / "projects")
    project_store.create_project("Brand Desk", tmp_path)

    assert "brand-desk" in cli.command_completions("/project open br", "br")


def test_slash_completer_shows_commands_after_slash():
    completer = cli.SlashCommandCompleter()

    completions = list(
        completer.get_completions(
            Document("/"),
            CompleteEvent(text_inserted=True),
        )
    )

    words = {completion.text for completion in completions}
    assert "/help" in words
    assert "/project" in words
    assert "/employees" in words
    assert "/models" in words
    assert "/workflow" in words
    assert "/interrupt" in words


def test_print_result_shows_boss_report_before_internal_records(capsys, tmp_path):
    result = cast(
        Any,
        SimpleNamespace(
            final_report="# 给老板的成果交付报告\n\n## 实际成果\nA working prototype.",
            workspace=tmp_path / "workspace",
            run_dir=tmp_path / "runs" / "run-1",
            change_dir=tmp_path / "runs" / "run-1" / "artifacts",
        ),
    )

    cli.print_result(result)

    captured = capsys.readouterr()
    report_index = captured.out.index("# 给老板的成果交付报告")
    internal_index = captured.out.index("Internal records:")
    assert report_index < internal_index
    assert "Product workspace:" in captured.out


def test_employee_prompt_path_resolves_known_prompt_files():
    assert cli.employee_prompt_path("olivia", "soul") == (
        PROFILE_ROOT / "olivia" / "soul.md"
    )
    assert cli.employee_prompt_path("OLIVIA", "system") == (
        PROFILE_ROOT / "olivia" / "system_suffix.md"
    )


def test_employee_prompt_path_rejects_unknown_employee():
    try:
        cli.employee_prompt_path("unknown", "soul")
    except ValueError as exc:
        assert "Unknown employee" in str(exc)
        assert "olivia" in str(exc)
    else:
        raise AssertionError("Expected ValueError for unknown employee")


def test_print_employee_list_shows_all_employees_and_edit_hint(capsys):
    cli.print_employee_list()

    captured = capsys.readouterr()
    for employee in EMPLOYEE_NAMES:
        assert f"- {employee}" in captured.out
    assert "Edit with: /edit <employee> [soul|system]" in captured.out


def test_print_workflow_shows_current_opc_flow(capsys):
    cli.print_workflow()

    captured = capsys.readouterr()
    assert "OPC workflow:" in captured.out
    assert "Boss -> Olivia" in captured.out
    assert "Tess + Quinn" in captured.out
    assert "Iris -> Boss-facing delivery report" in captured.out
    assert "each employee owns a task queue" in captured.out


def test_build_interrupted_task_keeps_new_requirement_authoritative():
    task = cli.build_interrupted_task(
        "做一个售后分流工具。",
        "改成客服质检看板，不要做售后分流。",
    )

    assert "原始需求：" in task
    assert "老板新的要求 / 修正：" in task
    assert "改成客服质检看板" in task
    assert "以老板新的要求 / 修正为准" in task
    assert "以新要求覆盖原始需求" in task


def test_open_prompt_file_uses_configured_editor(monkeypatch):
    commands: list[list[str]] = []

    def fake_run(command, check):
        commands.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("EDITOR", "code --wait")
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    assert cli.open_prompt_file("olivia", "system") == 0
    assert commands == [
        [
            "code",
            "--wait",
            str(PROFILE_ROOT / "olivia" / "system_suffix.md"),
        ]
    ]


def test_project_list_shows_empty_state(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(project_store, "PROJECTS_DIR", tmp_path / "projects")

    cli.print_project_list()

    captured = capsys.readouterr()
    assert "No saved OPC projects." in captured.out
    assert "/project new <name>" in captured.out


def test_interactive_project_context_reuses_previous_workspace(
    monkeypatch,
    tmp_path,
    capsys,
):
    monkeypatch.setattr(project_store, "PROJECTS_DIR", tmp_path / "projects")

    inputs = iter(
        [
            "/project new Brand Desk",
            "Build the first version.",
            "The delivery is too plain; improve the dashboard.",
            "/exit",
        ]
    )
    prompts: list[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return next(inputs)

    calls: list[tuple[Path, str, bool]] = []

    def fake_run_team_task(
        repo_path,
        task,
        *,
        progress,
        reuse_workspace=False,
        control=None,
    ):
        _ = control
        calls.append((repo_path, task, reuse_workspace))
        workspace = tmp_path / f"workspace-{len(calls)}"
        progress("Olivia queued: fake project task")
        return SimpleNamespace(
            final_report=(
                f"# 给老板的成果交付报告\n\n## 实际成果\nRun {len(calls)} complete."
            ),
            workspace=workspace,
            run_dir=tmp_path / "runs" / f"run-{len(calls)}",
            change_dir=tmp_path / "runs" / f"run-{len(calls)}" / "artifacts",
        )

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr("my_team.run_team.run_team_task", fake_run_team_task)

    assert cli.run_interactive(tmp_path) == 0

    project = project_store.load_project("brand-desk")
    context = project_store.read_project_context(project)

    assert len(calls) == 2
    assert calls[0][0] == tmp_path.resolve()
    assert calls[0][2] is False
    assert calls[1][0] == (tmp_path / "workspace-1").resolve()
    assert calls[1][2] is True
    assert "Run 1 complete." in calls[1][1]
    assert "The delivery is too plain" in calls[1][1]
    assert "Build the first version." in context
    assert "The delivery is too plain" in context
    assert "Olivia[brand-desk]> " in prompts

    captured = capsys.readouterr()
    assert "Project created and opened: Brand Desk (brand-desk)" in captured.out
