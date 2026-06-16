from my_team.employees import factory
from my_team.employees.prompt_loader import (
    EMPLOYEE_NAMES,
    PROFILE_ROOT,
    build_employee_prompt,
    load_system_suffix,
)


def test_each_employee_profile_has_soul_and_system_suffix():
    assert {"victoria", "leo", "sophie"} <= set(EMPLOYEE_NAMES)

    for employee in EMPLOYEE_NAMES:
        profile_dir = PROFILE_ROOT / employee

        assert (profile_dir / "soul.md").is_file()
        assert (profile_dir / "system_suffix.md").is_file()
        assert load_system_suffix(employee)


def test_each_employee_soul_has_operating_contract():
    required_sections = (
        "## Mission",
        "## Authority",
        "## Inputs",
        "## Operating Rules",
        "## Failure Handling",
        "## Output Contract",
        "## Handoff",
    )

    for employee in EMPLOYEE_NAMES:
        soul = (PROFILE_ROOT / employee / "soul.md").read_text()

        for section in required_sections:
            assert section in soul, f"{employee} soul.md is missing {section}"


def test_shared_prompt_rules_keep_workspace_and_log_boundaries():
    assert "artifacts/my_team/runs/" in factory.SHARED_EMPLOYEE_RULES
    assert "my_team/runs/" in factory.SHARED_EMPLOYEE_RULES
    assert "OpenHands event json" in factory.SHARED_EMPLOYEE_RULES
    assert "conversation logs" in factory.SHARED_EMPLOYEE_RULES
    assert "老板原话 > delta spec > proposal > interface/design > tasks" in (
        factory.SHARED_EMPLOYEE_RULES
    )


def test_frontend_and_stitch_prompt_contract_is_explicit():
    prompt = build_employee_prompt("maya")

    assert "generate_screen_from_text" in prompt
    assert "## UI Need Decision" in prompt
    assert "## Stitch Usage" in prompt
    assert "required` 或 `not_required" in prompt
    assert "不依赖私有图片、远程字体或外部服务" in prompt


def test_implementation_prompt_requires_delivery_and_validation_output():
    prompt = build_employee_prompt("devin")

    assert "FileEditor" in prompt
    assert "Completed Tasks" in prompt
    assert "Files Changed" in prompt
    assert "How to Run" in prompt
    assert "Validation" in prompt
    assert "不要通过削弱或改窄真实样本" in prompt


def test_business_risk_and_customer_success_profiles_are_present():
    victoria_prompt = build_employee_prompt("victoria")
    leo_prompt = build_employee_prompt("leo")
    sophie_prompt = build_employee_prompt("sophie")

    assert "## Business Fit" in victoria_prompt
    assert "## Success Metrics" in victoria_prompt
    assert "## Scope Guardrails" in victoria_prompt
    assert "## Risk Level" in leo_prompt
    assert "## Must Not Do" in leo_prompt
    assert "## Approval Gate" in leo_prompt
    assert "## Demo Path" in sophie_prompt
    assert "## Handoff Requirements" in sophie_prompt


def test_quality_prompts_have_review_and_test_decision_gates():
    tess_prompt = build_employee_prompt(
        "tess",
        shared_prompt_names=("common_rules.md", "tester_terminal_rules.md"),
    )
    quinn_prompt = build_employee_prompt(
        "quinn",
        shared_prompt_names=("common_rules.md", "reviewer_terminal_rules.md"),
    )

    assert "Requirement Coverage" in tess_prompt
    assert "Recommendation: pass / fail" in tess_prompt
    assert "每个 requirement 至少要映射到一个验证动作" in tess_prompt
    assert "Blocking Issues" in quinn_prompt
    assert "Merge Decision: approve / request_changes" in quinn_prompt
    assert "git --no-pager diff --stat" in quinn_prompt


def test_final_delivery_prompt_is_boss_facing():
    prompt = build_employee_prompt("iris")

    assert "# 给老板的成果交付报告" in prompt
    assert "## 实际成果" in prompt
    assert "## 客户需求满足情况" in prompt
    assert "## 如何查看 / 试用" in prompt
    assert "不要用“团队交付状态”“员工完成情况”作为主要结构" in prompt
    assert "禁止把 `Delivery Status: ready / blocked` 作为报告开头" in prompt
