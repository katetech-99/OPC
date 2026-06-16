from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path


PROFILE_ROOT = Path(__file__).with_name("profiles")
EMPLOYEE_NAMES = (
    "olivia",
    "victoria",
    "nora",
    "maya",
    "leo",
    "sophie",
    "ada",
    "miles",
    "devin",
    "tess",
    "quinn",
    "iris",
)


def load_prompt_file(relative_path: str) -> str:
    return (PROFILE_ROOT / relative_path).read_text(encoding="utf-8").strip()


def load_shared_prompt(filename: str) -> str:
    return load_prompt_file(f"shared/{filename}")


def build_employee_prompt(
    employee: str,
    *,
    shared_prompt_names: Sequence[str] = ("common_rules.md",),
) -> str:
    sections = [load_prompt_file(f"{employee}/soul.md")]
    sections.extend(load_shared_prompt(name) for name in shared_prompt_names)
    return "\n\n".join(section for section in sections if section).strip() + "\n"


def load_system_suffix(employee: str) -> str:
    return load_prompt_file(f"{employee}/system_suffix.md")
