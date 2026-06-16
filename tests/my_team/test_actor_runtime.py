import subprocess
from dataclasses import dataclass, field

from my_team import config, run_team
from my_team.actor_runtime import ActorRuntime, ActorTask
from my_team.run_team import (
    EMPLOYEE_MODELS,
    REPO_ROOT,
    RUNS_BASE_DIR,
    TEAM_ARTIFACTS_DIR,
    WORKTREE_BASE_DIR,
    TeamRunControl,
    TeamRunInterrupted,
    TokenUsageSummary,
    format_token_summary,
    normalize_interface_artifact,
    run_conversation,
    validate_spec_artifacts,
    write_artifact,
)


def test_developer_and_reviewer_use_different_models():
    assert EMPLOYEE_MODELS["devin"] != EMPLOYEE_MODELS["quinn"]


def test_team_artifact_paths_are_repo_local():
    assert TEAM_ARTIFACTS_DIR == REPO_ROOT / "artifacts" / "my_team"
    assert RUNS_BASE_DIR == TEAM_ARTIFACTS_DIR / "runs"
    assert WORKTREE_BASE_DIR == TEAM_ARTIFACTS_DIR / "worktrees"
    assert "/private/" not in str(TEAM_ARTIFACTS_DIR)
    assert "/private/" not in str(WORKTREE_BASE_DIR)


def test_actor_runtime_routes_tasks_between_employee_inboxes():
    events: list[tuple[str, str]] = []

    def make_handler(name: str):
        def handler(task: ActorTask) -> str:
            events.append((name, task.title))
            return f"{name}:{task.payload}"

        return handler

    runtime = ActorRuntime(
        {
            "olivia": make_handler("olivia"),
            "nora": make_handler("nora"),
            "iris": make_handler("iris"),
        }
    )

    def send_to_iris(spec: str) -> None:
        runtime.submit(
            "iris",
            title="release",
            payload=spec,
        )

    def send_to_nora(result: str) -> None:
        runtime.submit(
            "nora",
            title="spec",
            payload=result,
            on_complete=send_to_iris,
        )

    runtime.start()
    try:
        runtime.submit(
            "olivia",
            title="brief",
            payload="boss task",
            on_complete=send_to_nora,
        )
        runtime.wait_until_idle()
    finally:
        runtime.stop()

    assert events == [
        ("olivia", "brief"),
        ("nora", "spec"),
        ("iris", "release"),
    ]
    assert "olivia-" in runtime.task_board_markdown()


def test_token_usage_summary_formats_key_metrics():
    summary = TokenUsageSummary(
        prompt_tokens=1250,
        completion_tokens=500,
        reasoning_tokens=25,
        cache_read_tokens=1000,
        cost=0.0123,
    )

    formatted = format_token_summary(summary)

    assert "↑ input 1.25K" in formatted
    assert "↓ output 500" in formatted
    assert "reasoning 25" in formatted
    assert "cache read 1K" in formatted
    assert "total 1.77K" in formatted
    assert "$ 0.0123" in formatted


def test_run_conversation_reports_token_usage(monkeypatch, tmp_path):
    @dataclass
    class FakeUsage:
        prompt_tokens: int = 0
        completion_tokens: int = 0
        cache_read_tokens: int = 0
        cache_write_tokens: int = 0
        reasoning_tokens: int = 0

    class FakeMetrics:
        def __init__(self, prompt_tokens=0, completion_tokens=0, cost=0.0):
            self.accumulated_token_usage = FakeUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
            self.accumulated_cost = cost

        def deep_copy(self):
            return FakeMetrics(
                self.accumulated_token_usage.prompt_tokens,
                self.accumulated_token_usage.completion_tokens,
                self.accumulated_cost,
            )

        def diff(self, baseline):
            return FakeMetrics(
                self.accumulated_token_usage.prompt_tokens
                - baseline.accumulated_token_usage.prompt_tokens,
                self.accumulated_token_usage.completion_tokens
                - baseline.accumulated_token_usage.completion_tokens,
                self.accumulated_cost - baseline.accumulated_cost,
            )

    class FakeStats:
        def __init__(self):
            self.metrics = FakeMetrics()

        def get_combined_metrics(self):
            return self.metrics

    @dataclass
    class FakeState:
        events: list[object] = field(default_factory=list)
        stats: FakeStats = field(default_factory=FakeStats)

    class FakeConversation:
        def __init__(self, **kwargs):
            self.state = FakeState()

        def send_message(self, message):
            self.message = message

        def run(self):
            self.state.stats.metrics = FakeMetrics(
                prompt_tokens=120,
                completion_tokens=30,
                cost=0.01,
            )

    monkeypatch.setattr(run_team, "Conversation", FakeConversation)
    monkeypatch.setattr(run_team, "get_agent_final_response", lambda events: "done")

    usages: list[TokenUsageSummary] = []
    result = run_conversation(
        object(),
        str(tmp_path),
        "hello",
        tmp_path,
        "fake",
        on_usage=usages.append,
    )

    assert result == "done"
    assert usages == [
        TokenUsageSummary(prompt_tokens=120, completion_tokens=30, cost=0.01)
    ]


def test_run_conversation_interrupts_active_conversation(monkeypatch, tmp_path):
    @dataclass
    class FakeUsage:
        prompt_tokens: int = 0
        completion_tokens: int = 0
        cache_read_tokens: int = 0
        cache_write_tokens: int = 0
        reasoning_tokens: int = 0

    class FakeMetrics:
        def __init__(self):
            self.accumulated_token_usage = FakeUsage()
            self.accumulated_cost = 0.0

        def deep_copy(self):
            return FakeMetrics()

    class FakeStats:
        def get_combined_metrics(self):
            return FakeMetrics()

    @dataclass
    class FakeState:
        events: list[object] = field(default_factory=list)
        stats: FakeStats = field(default_factory=FakeStats)

    conversations = []
    control = TeamRunControl()

    class FakeConversation:
        def __init__(self, **kwargs):
            self.state = FakeState()
            self.interrupted = False
            conversations.append(self)

        def send_message(self, message):
            self.message = message

        async def arun(self):
            control.interrupt("Boss revised the requirement.")

        def interrupt(self):
            self.interrupted = True

    monkeypatch.setattr(run_team, "Conversation", FakeConversation)

    try:
        run_conversation(
            object(),
            str(tmp_path),
            "hello",
            tmp_path,
            "fake",
            control=control,
        )
    except TeamRunInterrupted as exc:
        assert "Boss revised" in str(exc)
    else:
        raise AssertionError("Expected TeamRunInterrupted")

    assert conversations[0].interrupted is True


def test_run_team_task_reports_progress_and_returns_run_paths(monkeypatch, tmp_path):
    source_repo = tmp_path / "source"
    worktree = tmp_path / "worktree"
    runs_dir = tmp_path / "runs"
    source_repo.mkdir()
    worktree.mkdir()

    monkeypatch.setenv(config.CONFIG_DIR_ENV, str(tmp_path / "config"))
    for key in config.MODEL_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(run_team, "RUNS_BASE_DIR", runs_dir)
    monkeypatch.setattr(run_team, "create_task_worktree", lambda repo, run_id: worktree)
    monkeypatch.setattr(run_team, "collect_workspace_overview", lambda repo: "overview")
    monkeypatch.setattr(run_team, "load_stitch_mcp_config", lambda: {})
    monkeypatch.setattr(
        run_team,
        "build_team_agents",
        lambda stitch_config, employee_models=None: {"olivia": object()},
    )

    def fake_run_actor_team(**kwargs):
        kwargs["progress"]("Olivia queued: fake task")
        return "# 给老板的成果交付报告\n\n## 实际成果\nA working prototype."

    monkeypatch.setattr(run_team, "run_actor_team", fake_run_actor_team)

    events: list[str] = []
    result = run_team.run_team_task(
        source_repo, "Build a local tool", progress=events.append
    )

    assert result.final_report.startswith("# 给老板的成果交付报告")
    assert result.workspace == worktree
    assert result.run_dir.parent == runs_dir
    assert result.change_dir.parent == result.run_dir / "artifacts"
    assert (result.run_dir / "user_task.md").read_text(encoding="utf-8") == (
        "Build a local tool"
    )
    assert any(event.startswith("Run created:") for event in events)
    assert any(event.startswith("Isolated worktree ready:") for event in events)
    assert "Stitch MCP: not_configured" in events
    assert "Team assembled" in events
    assert "Olivia queued: fake task" in events


def test_run_team_task_can_reuse_existing_workspace(monkeypatch, tmp_path):
    workspace = tmp_path / "project-workspace"
    runs_dir = tmp_path / "runs"
    workspace.mkdir()

    def fail_create_worktree(repo, run_id):
        raise AssertionError("create_task_worktree should not be called")

    monkeypatch.setenv(config.CONFIG_DIR_ENV, str(tmp_path / "config"))
    for key in config.MODEL_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(run_team, "RUNS_BASE_DIR", runs_dir)
    monkeypatch.setattr(run_team, "create_task_worktree", fail_create_worktree)
    monkeypatch.setattr(run_team, "collect_workspace_overview", lambda repo: "overview")
    monkeypatch.setattr(run_team, "load_stitch_mcp_config", lambda: {})
    monkeypatch.setattr(
        run_team,
        "build_team_agents",
        lambda stitch_config, employee_models=None: {"olivia": object()},
    )
    monkeypatch.setattr(
        run_team,
        "run_actor_team",
        lambda **kwargs: "# 给老板的成果交付报告",
    )

    events: list[str] = []
    result = run_team.run_team_task(
        workspace,
        "Please refine this project",
        progress=events.append,
        reuse_workspace=True,
    )

    assert result.workspace == workspace.resolve()
    assert any(event.startswith("Project workspace restored:") for event in events)


def test_run_team_task_uses_configured_employee_models(monkeypatch, tmp_path):
    source_repo = tmp_path / "source"
    worktree = tmp_path / "worktree"
    runs_dir = tmp_path / "runs"
    config_dir = tmp_path / "config"
    source_repo.mkdir()
    worktree.mkdir()

    monkeypatch.setenv(config.CONFIG_DIR_ENV, str(config_dir))
    for key in config.MODEL_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    config.write_user_config(
        {
            "OPENAI_BASE_URL": "https://llm.example/v1",
            "OPENAI_API_KEY": "llm-key",
            "OPC_MODEL_DEVIN": "openai/custom-builder",
            "OPC_MODEL_QUINN": "openai/custom-reviewer",
        }
    )
    monkeypatch.setattr(run_team, "RUNS_BASE_DIR", runs_dir)
    monkeypatch.setattr(run_team, "create_task_worktree", lambda repo, run_id: worktree)
    monkeypatch.setattr(run_team, "collect_workspace_overview", lambda repo: "overview")
    monkeypatch.setattr(run_team, "load_stitch_mcp_config", lambda: {})

    captured_models: list[dict[str, str]] = []

    def fake_build_team_agents(stitch_config, employee_models=None):
        _ = stitch_config
        captured_models.append(dict(employee_models or {}))
        return {"olivia": object()}

    monkeypatch.setattr(run_team, "build_team_agents", fake_build_team_agents)
    monkeypatch.setattr(
        run_team,
        "run_actor_team",
        lambda **kwargs: "# 给老板的成果交付报告",
    )

    result = run_team.run_team_task(source_repo, "Build a local tool")
    model_report = (result.run_dir / "employee_models.md").read_text(encoding="utf-8")

    assert captured_models[0]["devin"] == "openai/custom-builder"
    assert captured_models[0]["quinn"] == "openai/custom-reviewer"
    assert "- devin: openai/custom-builder" in model_report
    assert "- quinn: openai/custom-reviewer" in model_report


def test_create_task_worktree_snapshots_untracked_workspace_under_parent_git(
    monkeypatch,
    tmp_path,
):
    parent_repo = tmp_path / "home"
    source_workspace = (
        parent_repo
        / ".nvm"
        / "versions"
        / "node"
        / "v24.15.0"
        / "lib"
        / "node_modules"
        / "@katetech-99"
        / "opc"
    )
    source_workspace.mkdir(parents=True)
    (parent_repo / "README.md").write_text("# home repo\n", encoding="utf-8")
    (source_workspace / "package.json").write_text("{}", encoding="utf-8")

    subprocess.run(["git", "-C", str(parent_repo), "init"], check=True)
    subprocess.run(
        ["git", "-C", str(parent_repo), "config", "user.name", "Tester"],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(parent_repo),
            "config",
            "user.email",
            "tester@example.com",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", str(parent_repo), "add", "README.md"], check=True)
    subprocess.run(
        ["git", "-C", str(parent_repo), "commit", "-m", "baseline"],
        check=True,
        capture_output=True,
        text=True,
    )

    monkeypatch.setattr(run_team, "WORKTREE_BASE_DIR", tmp_path / "worktrees")

    workspace = run_team.create_task_worktree(source_workspace, "run-1")

    assert workspace == (tmp_path / "worktrees" / "run-1" / "workspace").resolve()
    assert (workspace / "package.json").read_text(encoding="utf-8") == "{}"
    assert ".nvm" not in workspace.parts
    assert run_team.run_git(workspace, "ls-files") == "package.json"


def test_interface_artifact_is_normalized_for_required_headings(tmp_path):
    change_dir = tmp_path / "change"
    interface = normalize_interface_artifact(
        """
UI Need Decision: required
Stitch Usage: configured
Screens / States: Homepage, mobile homepage
Handoff to Ada and Devin: Build a static landing page.
""",
        "configured",
    )

    write_artifact(
        change_dir,
        "business.md",
        """
## Business Fit
Homepage is a valid visual proof.
## Target Customer / User
Brand visitor.
## Value Hypothesis
The page communicates value quickly.
## Success Metrics
Brand, offer, and CTA are visible.
## Scope Guardrails
No backend.
## Open Business Risks
Visual polish is subjective.
""",
    )
    write_artifact(
        change_dir,
        "proposal.md",
        """
## Why
Need a homepage.
## What Changes
Add a visual landing page.
## Capabilities
Static homepage.
## Impact
No backend.
""",
    )
    write_artifact(
        change_dir,
        "design.md",
        """
## Context
Static frontend.
## Goals / Non-Goals
Homepage only.
## Decisions
Use HTML and CSS.
## Risks / Trade-offs
No runtime data.
""",
    )
    write_artifact(change_dir, "interface.md", interface)
    write_artifact(
        change_dir,
        "risk.md",
        """
## Risk Level
Low.
## Key Risks
Misleading claims.
## Must Not Do
Do not collect real user data.
## Required Safeguards
Use local static content.
## Verification Checks
Confirm no external service dependency.
## Approval Gate
No blocking risk for a local prototype.
""",
    )
    write_artifact(
        change_dir,
        "customer_handoff.md",
        """
## Target User
Prospective customer.
## Demo Path
Open the homepage.
## Adoption Notes
Review first viewport.
## Customer-Facing Copy
Local static prototype.
## Feedback Questions
Does the brand feel clear?
## Handoff Requirements
Provide local open instructions.
""",
    )
    write_artifact(change_dir, "tasks.md", "- [ ] 1.1 Build homepage")
    write_artifact(
        change_dir,
        "specs/change/spec.md",
        """
## ADDED Requirements
### Requirement: R1 Homepage
#### Scenario: User opens the homepage
WHEN the user opens the local page
THEN the brand homepage is shown
""",
    )

    assert "## UI Need Decision" in interface
    assert "## Screens / States" in interface
    assert "## Handoff to Ada and Devin" in interface
    assert validate_spec_artifacts(change_dir) == []
