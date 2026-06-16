from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class EmployeeDisplay:
    key: str
    name: str
    code: str
    role: str
    style: str


EMPLOYEE_DISPLAYS: dict[str, EmployeeDisplay] = {
    "olivia": EmployeeDisplay("olivia", "Olivia", "OL", "Chief of Staff", "cyan"),
    "victoria": EmployeeDisplay(
        "victoria",
        "Victoria",
        "VI",
        "Business Strategy",
        "yellow",
    ),
    "nora": EmployeeDisplay("nora", "Nora", "NO", "Product Spec", "bright_blue"),
    "maya": EmployeeDisplay("maya", "Maya", "MA", "Interface Design", "magenta"),
    "leo": EmployeeDisplay("leo", "Leo", "LE", "Risk", "red"),
    "sophie": EmployeeDisplay(
        "sophie",
        "Sophie",
        "SO",
        "Customer Success",
        "green",
    ),
    "ada": EmployeeDisplay("ada", "Ada", "AD", "Architecture", "blue"),
    "miles": EmployeeDisplay("miles", "Miles", "MI", "Planning", "bright_yellow"),
    "devin": EmployeeDisplay(
        "devin",
        "Devin",
        "DE",
        "Implementation",
        "bright_green",
    ),
    "tess": EmployeeDisplay("tess", "Tess", "TE", "QA", "bright_magenta"),
    "quinn": EmployeeDisplay("quinn", "Quinn", "QU", "Review", "bright_red"),
    "iris": EmployeeDisplay("iris", "Iris", "IR", "Delivery", "bright_cyan"),
}


def employee_key(value: str) -> str:
    return value.strip().split("/", maxsplit=1)[0].lower()


def employee_display(value: str) -> EmployeeDisplay | None:
    return EMPLOYEE_DISPLAYS.get(employee_key(value))


def employee_badge(value: str) -> str:
    display = employee_display(value)
    if display is None:
        return value.strip()
    return f"[{display.code}] {display.name}"


def employee_title(value: str, suffix: str) -> str:
    display = employee_display(value)
    if display is None:
        return f"{value.title()} {suffix}"
    return f"{display.code} {display.name} {suffix}"
