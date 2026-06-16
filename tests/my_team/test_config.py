from my_team import config


def clear_config_env(monkeypatch):
    for key in config.CONFIG_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_write_and_load_user_config(monkeypatch, tmp_path):
    monkeypatch.setenv(config.CONFIG_DIR_ENV, str(tmp_path))
    clear_config_env(monkeypatch)

    path = config.write_user_config(
        {
            "OPENAI_BASE_URL": "https://llm.example/v1",
            "OPENAI_API_KEY": "secret-key",
            "STITCH_API_KEY": "stitch-key",
            "OPC_MODEL_DEVIN": "openai/qwen-latest",
            "IGNORED": "value",
        }
    )

    assert path == tmp_path / "config.env"
    assert "IGNORED" not in path.read_text(encoding="utf-8")

    values = config.load_user_config()

    assert values["OPENAI_BASE_URL"] == "https://llm.example/v1"
    assert values["OPENAI_API_KEY"] == "secret-key"
    assert values["OPC_MODEL_DEVIN"] == "openai/qwen-latest"
    assert config.config_status().is_ready


def test_environment_values_override_config_file(monkeypatch, tmp_path):
    monkeypatch.setenv(config.CONFIG_DIR_ENV, str(tmp_path))
    clear_config_env(monkeypatch)
    config.write_user_config(
        {
            "OPENAI_BASE_URL": "https://file.example/v1",
            "OPENAI_API_KEY": "file-key",
        }
    )
    monkeypatch.setenv("OPENAI_API_KEY", "env-key")

    values = config.effective_config_values()

    assert values["OPENAI_BASE_URL"] == "https://file.example/v1"
    assert values["OPENAI_API_KEY"] == "env-key"


def test_redact_secret_keeps_short_values_hidden():
    assert config.redact_secret("") == "(not set)"
    assert config.redact_secret("short") == "*****"
    assert config.redact_secret("sk-1234567890") == "sk-1...7890"


def test_effective_employee_models_use_defaults_and_overrides(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv(config.CONFIG_DIR_ENV, str(tmp_path))
    clear_config_env(monkeypatch)
    config.write_user_config(
        {
            "OPENAI_BASE_URL": "https://file.example/v1",
            "OPENAI_API_KEY": "file-key",
            "OPC_MODEL_DEVIN": "openai/qwen-latest",
            "OPC_MODEL_QUINN": "openai/deepseek-medium",
        }
    )
    monkeypatch.setenv("OPC_MODEL_TESS", "openai/tester")

    models = config.effective_employee_models()

    assert models["olivia"] == config.DEFAULT_EMPLOYEE_MODELS["olivia"]
    assert models["devin"] == "openai/qwen-latest"
    assert models["quinn"] == "openai/deepseek-medium"
    assert models["tess"] == "openai/tester"


def test_validate_employee_models_rejects_shared_developer_reviewer_model():
    models = dict(config.DEFAULT_EMPLOYEE_MODELS)
    models["quinn"] = models["devin"]

    assert "devin and quinn must use different models" in (
        config.validate_employee_models(models)
    )
