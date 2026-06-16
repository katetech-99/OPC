from __future__ import annotations

from threading import Lock

from rich.console import Console, RenderableType
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

from my_team.employee_display import employee_display, employee_title
from openhands.sdk.conversation.visualizer import ConversationVisualizerBase
from openhands.sdk.event import (
    ActionEvent,
    AgentErrorEvent,
    Event,
    MessageEvent,
    ObservationEvent,
    UserRejectObservation,
)
from openhands.sdk.llm import content_to_str


MAX_PREVIEW_LINES = 10
MAX_PREVIEW_CHARS = 1600


def looks_like_markdown(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False

    lines = stripped.splitlines()
    for line in lines:
        clean = line.strip()
        if clean.startswith(("# ", "## ", "### ", "#### ", "##### ")):
            return True
        if clean.startswith(("- ", "* ", "> ", "- [ ] ", "- [x] ", "- [X] ")):
            return True
        if clean.startswith("1. ") or clean.startswith("```"):
            return True
        if clean.count("|") >= 2:
            return True
    return False


def preview_text(
    text: str,
    *,
    max_lines: int = MAX_PREVIEW_LINES,
    max_chars: int = MAX_PREVIEW_CHARS,
) -> str:
    normalized_lines = [line.rstrip() for line in text.strip().splitlines()]
    normalized = "\n".join(normalized_lines)
    if len(normalized) <= max_chars and len(normalized_lines) <= max_lines:
        return normalized

    clipped_lines = normalized_lines[:max_lines]
    clipped = "\n".join(clipped_lines)
    if len(clipped) > max_chars:
        clipped = clipped[:max_chars].rstrip()
    return clipped.rstrip() + "\n..."


class OPCConversationVisualizer(ConversationVisualizerBase):
    _print_lock = Lock()

    def __init__(self, employee: str, console: Console | None = None) -> None:
        super().__init__()
        display = employee_display(employee)
        self.employee = employee.title()
        self.employee_style = display.style if display is not None else "cyan"
        self._console = console or Console(highlight=False, soft_wrap=True)

    def on_event(self, event: Event) -> None:
        output = self._render_event(event)
        if output is None:
            return
        with self._print_lock:
            self._console.print(output)

    def _render_event(self, event: Event) -> RenderableType | None:
        if isinstance(event, MessageEvent):
            return self._render_message(event)
        if isinstance(event, ActionEvent):
            return self._render_action(event)
        if isinstance(event, ObservationEvent):
            return self._render_observation(event)
        if isinstance(event, UserRejectObservation):
            return self._render_rejection(event)
        if isinstance(event, AgentErrorEvent):
            return self._render_error(event)
        return None

    def _render_message(self, event: MessageEvent) -> RenderableType | None:
        if event.llm_message.role == "user":
            return None

        text = "".join(content_to_str(event.llm_message.content)).strip()
        if not text:
            return None

        title = employee_title(self.employee, "response")
        if looks_like_markdown(text):
            return Panel(
                Markdown(text),
                title=title,
                border_style=self.employee_style,
                padding=(1, 2),
            )
        return Panel(
            Text(preview_text(text)),
            title=title,
            border_style=self.employee_style,
            padding=(1, 2),
        )

    def _render_action(self, event: ActionEvent) -> RenderableType:
        summary = event.summary or "Working"
        body = Text()
        body.append(summary, style="white")
        body.append("\nTool: ", style="dim")
        body.append(event.tool_name, style="blue")
        return Panel(
            body,
            title=employee_title(self.employee, "action"),
            border_style=self.employee_style,
            padding=(0, 1),
        )

    def _render_observation(self, event: ObservationEvent) -> RenderableType | None:
        text = event.observation.visualize.plain.strip()
        if not text:
            return None

        preview = preview_text(text)
        if looks_like_markdown(preview):
            content = Markdown(preview)
        else:
            content = Text(preview)
        return Panel(
            content,
            title=employee_title(self.employee, f"observation: {event.tool_name}"),
            border_style=self.employee_style,
            padding=(0, 1),
        )

    def _render_rejection(self, event: UserRejectObservation) -> RenderableType:
        body = Text()
        body.append("Tool: ", style="dim")
        body.append(event.tool_name, style="red")
        body.append("\n")
        body.append(preview_text(event.rejection_reason), style="red")
        return Panel(
            body,
            title=employee_title(self.employee, "action blocked"),
            border_style="red",
            padding=(0, 1),
        )

    def _render_error(self, event: AgentErrorEvent) -> RenderableType:
        return Panel(
            Text(preview_text(event.error), style="red"),
            title=employee_title(self.employee, "error"),
            border_style="red",
            padding=(0, 1),
        )

    def create_sub_visualizer(
        self,
        agent_id: str,
    ) -> OPCConversationVisualizer:
        return OPCConversationVisualizer(
            f"{self.employee}/{agent_id}",
            console=self._console,
        )
