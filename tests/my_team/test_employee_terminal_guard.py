from my_team.employee_terminal_guard import (
    has_shell_control,
    is_allowed,
    normalize_git_workspace_command,
)


def test_reviewer_allows_safe_git_variants_and_limited_find():
    assert is_allowed("reviewer", ["git", "status", "--short"])
    assert is_allowed("reviewer", ["git", "status", "--short", "--untracked-files=all"])
    assert is_allowed("reviewer", ["git", "--no-pager", "diff"])
    assert is_allowed("reviewer", ["git", "--no-pager", "diff", "--stat"])
    assert is_allowed("reviewer", ["git", "--no-pager", "diff", "--name-only"])
    assert is_allowed("reviewer", ["find", ".", "-maxdepth", "2", "-type", "f"])


def test_reviewer_still_rejects_file_reads_and_tests():
    assert not is_allowed("reviewer", ["cat", "README.md"])
    assert not is_allowed("reviewer", ["pytest"])


def test_git_c_current_workspace_normalizes_for_reviewer(tmp_path):
    parts = normalize_git_workspace_command(
        ["git", "-C", str(tmp_path), "status", "--short"],
        str(tmp_path),
    )

    assert parts == ["git", "status", "--short"]
    assert is_allowed("reviewer", parts)


def test_git_c_other_workspace_is_not_normalized(tmp_path):
    workspace = tmp_path / "workspace"
    other = tmp_path / "other"
    workspace.mkdir()
    other.mkdir()

    parts = normalize_git_workspace_command(
        ["git", "-C", str(other), "status", "--short"],
        str(workspace),
    )

    assert parts == ["git", "-C", str(other), "status", "--short"]
    assert not is_allowed("reviewer", parts)


def test_shell_control_detection_still_blocks_command_chains():
    assert has_shell_control(["git", "status", "--short", "&&", "git", "diff"])
