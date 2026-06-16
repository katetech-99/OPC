from rich.console import Console

from my_team.opc_visualizer import (
    OPCConversationVisualizer,
    looks_like_markdown,
    preview_text,
)
from openhands.sdk.event import MessageEvent
from openhands.sdk.llm import Message, TextContent


def test_looks_like_markdown_detects_structured_agent_output():
    assert looks_like_markdown("# Heading\n\n- Item")
    assert looks_like_markdown("## 实际成果\n\n内容")
    assert not looks_like_markdown("Plain one-line status.")


def test_preview_text_clips_long_output():
    content = "\n".join(f"line {index}" for index in range(20))

    preview = preview_text(content, max_lines=3, max_chars=200)

    assert preview == "line 0\nline 1\nline 2\n..."


def test_visualizer_renders_markdown_agent_message_without_source_markers():
    console = Console(record=True, force_terminal=False, width=80)
    visualizer = OPCConversationVisualizer("iris", console=console)
    event = MessageEvent(
        source="agent",
        llm_message=Message(
            role="assistant",
            content=[
                TextContent(
                    text=(
                        "# 给老板的成果交付报告\n\n"
                        "## 实际成果\n\n"
                        "- A working prototype."
                    )
                )
            ],
        ),
    )

    visualizer.on_event(event)

    output = console.export_text()
    assert "IR Iris response" in output
    assert "给老板的成果交付报告" in output
    assert "实际成果" in output
    assert "# 给老板" not in output
    assert "## 实际成果" not in output


def test_visualizer_skips_internal_user_prompt():
    console = Console(record=True, force_terminal=False, width=80)
    visualizer = OPCConversationVisualizer("olivia", console=console)
    event = MessageEvent(
        source="user",
        llm_message=Message(
            role="user",
            content=[TextContent(text="# Internal prompt\n\nDo not display this.")],
        ),
    )

    visualizer.on_event(event)

    assert console.export_text() == ""
