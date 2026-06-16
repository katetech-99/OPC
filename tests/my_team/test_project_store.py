from types import SimpleNamespace
from typing import Any, cast

from my_team import project_store


def test_project_store_creates_and_records_project_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(project_store, "PROJECTS_DIR", tmp_path / "projects")

    project = project_store.create_project("Client Portal Refresh", tmp_path)
    result = cast(
        Any,
        SimpleNamespace(
            final_report=(
                "# 给老板的成果交付报告\n\n## 客户需求满足情况\nValidated homepage."
            ),
            workspace=tmp_path / "workspace-v1",
            run_dir=tmp_path / "runs" / "run-1",
            change_dir=tmp_path / "runs" / "run-1" / "artifacts" / "change",
        ),
    )

    project = project_store.record_project_run(
        project,
        boss_message="The homepage needs a clearer CTA.",
        result=result,
    )
    loaded = project_store.load_project("client-portal-refresh")
    context = project_store.read_project_context(loaded)

    assert project.slug == "client-portal-refresh"
    assert loaded.active_workspace == str(tmp_path / "workspace-v1")
    assert len(loaded.runs) == 1
    assert "The homepage needs a clearer CTA." in context
    assert "客户需求满足情况" in context


def test_build_project_task_includes_previous_context(monkeypatch, tmp_path):
    monkeypatch.setattr(project_store, "PROJECTS_DIR", tmp_path / "projects")

    project = project_store.create_project("Ops Tool", tmp_path)
    project.context_path.write_text(
        "# OPC Project Context: Ops Tool\n\nPrevious delivery summary.",
        encoding="utf-8",
    )

    task = project_store.build_project_task(project, "Please add filters.")

    assert "Previous delivery summary." in task
    assert "老板这次的新反馈/需求" in task
    assert "Please add filters." in task
