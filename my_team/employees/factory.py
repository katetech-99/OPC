from __future__ import annotations

from my_team.employees.prompt_loader import (
    build_employee_prompt,
    load_shared_prompt,
    load_system_suffix,
)
from openhands.sdk import Agent, AgentContext, Tool
from openhands.sdk.context import Skill
from openhands.tools.file_editor import FileEditorTool
from openhands.tools.terminal import TerminalTool


SHARED_EMPLOYEE_RULES = load_shared_prompt("common_rules.md")
TESTER_TERMINAL_RULES = load_shared_prompt("tester_terminal_rules.md")
REVIEWER_TERMINAL_RULES = load_shared_prompt("reviewer_terminal_rules.md")


def employee_context(
    name: str,
    *,
    shared_prompt_names: tuple[str, ...] = ("common_rules.md",),
) -> AgentContext:
    return AgentContext(
        skills=[
            Skill(
                name=name,
                content=build_employee_prompt(
                    name,
                    shared_prompt_names=shared_prompt_names,
                ),
            )
        ],
        system_message_suffix=load_system_suffix(name),
    )


def create_olivia(llm):
    return Agent(
        llm=llm,
        tools=[],
        agent_context=employee_context("olivia"),
    )


def create_nora(llm):
    return Agent(
        llm=llm,
        tools=[],
        agent_context=employee_context("nora"),
    )


def create_victoria(llm):
    return Agent(
        llm=llm,
        tools=[],
        agent_context=employee_context("victoria"),
    )


def create_leo(llm):
    return Agent(
        llm=llm,
        tools=[],
        agent_context=employee_context("leo"),
    )


def create_sophie(llm):
    return Agent(
        llm=llm,
        tools=[],
        agent_context=employee_context("sophie"),
    )


def create_miles(llm):
    return Agent(
        llm=llm,
        tools=[],
        agent_context=employee_context("miles"),
    )


def create_ada(llm):
    return Agent(
        llm=llm,
        tools=[],
        agent_context=employee_context("ada"),
    )


def create_maya(llm, stitch_mcp_config=None):
    return Agent(
        llm=llm,
        tools=[],
        mcp_config=stitch_mcp_config or {},
        filter_tools_regex=(
            "^(create_project|get_project|list_projects|get_screen|list_screens|"
            "generate_screen_from_text|edit_screens|generate_variants|"
            "create_design_system|update_design_system|list_design_systems|"
            "apply_design_system)$"
        ),
        agent_context=employee_context("maya"),
    )


def create_devin(llm):
    return Agent(
        llm=llm,
        tools=[
            Tool(name=TerminalTool.name),
            Tool(name=FileEditorTool.name),
        ],
        agent_context=employee_context("devin"),
    )


def create_tess(llm):
    return Agent(
        llm=llm,
        tools=[Tool(name=TerminalTool.name)],
        agent_context=employee_context(
            "tess",
            shared_prompt_names=("common_rules.md", "tester_terminal_rules.md"),
        ),
    )


def create_quinn(llm):
    return Agent(
        llm=llm,
        tools=[Tool(name=TerminalTool.name)],
        agent_context=employee_context(
            "quinn",
            shared_prompt_names=("common_rules.md", "reviewer_terminal_rules.md"),
        ),
    )


def create_iris(llm):
    return Agent(
        llm=llm,
        tools=[],
        agent_context=employee_context("iris"),
    )
