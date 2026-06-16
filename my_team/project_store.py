from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from my_team.run_team import TeamRunResult


REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = REPO_ROOT / "artifacts" / "my_team" / "projects"


@dataclass(slots=True)
class ProjectRecord:
    slug: str
    name: str
    base_repo_path: str
    created_at: str
    updated_at: str
    active_workspace: str | None = None
    runs: list[dict[str, str]] = field(default_factory=list)

    @property
    def directory(self) -> Path:
        return PROJECTS_DIR / self.slug

    @property
    def metadata_path(self) -> Path:
        return self.directory / "project.json"

    @property
    def context_path(self) -> Path:
        return self.directory / "context.md"


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def slugify_project_name(name: str) -> str:
    words: list[str] = []
    current: list[str] = []
    for char in name.lower():
        if char.isascii() and char.isalnum():
            current.append(char)
        elif current:
            words.append("".join(current))
            current = []
    if current:
        words.append("".join(current))
    return "-".join(words).strip("-") or "project"


def _unique_slug(name: str) -> str:
    base_slug = slugify_project_name(name)
    slug = base_slug
    index = 2
    while (PROJECTS_DIR / slug / "project.json").exists():
        slug = f"{base_slug}-{index}"
        index += 1
    return slug


def _record_from_data(data: dict[str, Any]) -> ProjectRecord:
    runs = data.get("runs", [])
    if not isinstance(runs, list):
        runs = []
    return ProjectRecord(
        slug=str(data["slug"]),
        name=str(data["name"]),
        base_repo_path=str(data["base_repo_path"]),
        created_at=str(data["created_at"]),
        updated_at=str(data["updated_at"]),
        active_workspace=(
            str(data["active_workspace"]) if data.get("active_workspace") else None
        ),
        runs=[dict(run) for run in runs if isinstance(run, dict)],
    )


def save_project(record: ProjectRecord) -> None:
    record.directory.mkdir(parents=True, exist_ok=True)
    record.metadata_path.write_text(
        json.dumps(asdict(record), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if not record.context_path.exists():
        record.context_path.write_text(
            f"# OPC Project Context: {record.name}\n\n",
            encoding="utf-8",
        )


def create_project(name: str, base_repo_path: Path) -> ProjectRecord:
    now = utc_now()
    record = ProjectRecord(
        slug=_unique_slug(name),
        name=name.strip(),
        base_repo_path=str(base_repo_path.resolve()),
        created_at=now,
        updated_at=now,
    )
    save_project(record)
    return record


def load_project(slug_or_name: str) -> ProjectRecord:
    query = slug_or_name.strip()
    direct_path = PROJECTS_DIR / query / "project.json"
    if direct_path.is_file():
        return _record_from_data(json.loads(direct_path.read_text(encoding="utf-8")))

    normalized_query = query.casefold()
    for record in list_projects():
        if record.name.casefold() == normalized_query:
            return record

    raise ValueError(f"Project not found: {slug_or_name}")


def list_projects() -> list[ProjectRecord]:
    if not PROJECTS_DIR.exists():
        return []

    records: list[ProjectRecord] = []
    for metadata_path in sorted(PROJECTS_DIR.glob("*/project.json")):
        records.append(
            _record_from_data(json.loads(metadata_path.read_text(encoding="utf-8")))
        )
    return sorted(records, key=lambda record: record.updated_at, reverse=True)


def read_project_context(record: ProjectRecord) -> str:
    if not record.context_path.exists():
        return ""
    return record.context_path.read_text(encoding="utf-8").strip()


def project_workspace(record: ProjectRecord) -> Path:
    return Path(record.active_workspace or record.base_repo_path).resolve()


def build_project_task(record: ProjectRecord, boss_message: str) -> str:
    context = read_project_context(record) or "(This project has no previous runs.)"
    return f"""
这是 OPC 项目 `{record.name}` 的连续迭代。

项目上下文来自项目记录，不是运行日志：
{context}

老板这次的新反馈/需求：
{boss_message}

要求：
- 把这次内容视为对当前项目的下一轮迭代。
- 不要丢掉上一轮已经交付且仍然有效的能力。
- 如果老板表达的是不满意、修改意见或补充功能，先判断它影响交付形式、
  功能实现、视觉设计、验证方式还是客户演示路径。
- 团队应该基于当前项目 workspace 继续优化，而不是重新做一个无关项目。
""".strip()


def record_project_run(
    record: ProjectRecord,
    *,
    boss_message: str,
    result: TeamRunResult,
) -> ProjectRecord:
    now = utc_now()
    run_index = len(record.runs) + 1
    run_entry = {
        "run_index": str(run_index),
        "boss_message": boss_message,
        "workspace": str(result.workspace),
        "run_dir": str(result.run_dir),
        "change_dir": str(result.change_dir),
        "recorded_at": now,
    }
    record.runs.append(run_entry)
    record.active_workspace = str(result.workspace)
    record.updated_at = now
    save_project(record)

    with record.context_path.open("a", encoding="utf-8") as context_file:
        context_file.write(
            f"""
## Run {run_index} - {now}

### Boss Request
{boss_message.strip()}

### Workspace
{result.workspace}

### Spec Artifacts
{result.change_dir}

### Final Team Summary
{result.final_report.strip()}

"""
        )
    return record
