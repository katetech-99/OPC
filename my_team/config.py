from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from my_team.employees.prompt_loader import EMPLOYEE_NAMES


CONFIG_DIR_ENV = "OPC_CONFIG_DIR"
CONFIG_FILE_NAME = "config.env"
REQUIRED_ENV_KEYS = ("OPENAI_API_KEY", "OPENAI_BASE_URL")
STITCH_ENV_KEYS = (
    "STITCH_API_KEY",
    "STITCH_ACCESS_TOKEN",
    "GOOGLE_CLOUD_PROJECT",
    "MY_TEAM_STITCH_MCP_CONFIG",
    "MY_TEAM_STITCH_MCP_SERVER_NAME",
)
MODEL_ENV_PREFIX = "OPC_MODEL_"
DEEPSEEK_FLASH_MODEL = "openai/deepseek-medium"
QWEN_LATEST_MODEL = "openai/qwen-latest"
DEFAULT_EMPLOYEE_MODELS = {
    "olivia": QWEN_LATEST_MODEL,
    "victoria": QWEN_LATEST_MODEL,
    "nora": QWEN_LATEST_MODEL,
    "maya": QWEN_LATEST_MODEL,
    "leo": DEEPSEEK_FLASH_MODEL,
    "sophie": QWEN_LATEST_MODEL,
    "ada": QWEN_LATEST_MODEL,
    "miles": DEEPSEEK_FLASH_MODEL,
    "devin": QWEN_LATEST_MODEL,
    "tess": DEEPSEEK_FLASH_MODEL,
    "quinn": DEEPSEEK_FLASH_MODEL,
    "iris": DEEPSEEK_FLASH_MODEL,
}


def employee_model_env_key(employee: str) -> str:
    return MODEL_ENV_PREFIX + employee.strip().upper()


MODEL_ENV_KEYS = tuple(employee_model_env_key(employee) for employee in EMPLOYEE_NAMES)
OPTIONAL_ENV_KEYS = (*STITCH_ENV_KEYS, *MODEL_ENV_KEYS)
CONFIG_ENV_KEYS = (*REQUIRED_ENV_KEYS, *OPTIONAL_ENV_KEYS)


@dataclass(frozen=True, slots=True)
class ConfigStatus:
    path: Path
    values: dict[str, str]
    missing_required: tuple[str, ...]

    @property
    def is_ready(self) -> bool:
        return not self.missing_required


def config_dir() -> Path:
    configured = os.environ.get(CONFIG_DIR_ENV)
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".opc"


def config_path() -> Path:
    return config_dir() / CONFIG_FILE_NAME


def parse_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}

    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        if key not in CONFIG_ENV_KEYS:
            continue
        values[key] = value.strip()
    return values


def load_user_config(*, override: bool = False) -> dict[str, str]:
    values = parse_env_file(config_path())
    for key, value in values.items():
        if override or key not in os.environ:
            os.environ[key] = value
    return values


def effective_config_values() -> dict[str, str]:
    values = parse_env_file(config_path())
    for key in CONFIG_ENV_KEYS:
        env_value = os.environ.get(key)
        if env_value:
            values[key] = env_value
    return values


def employee_models_from_values(
    values: dict[str, str],
    *,
    defaults: dict[str, str] | None = None,
) -> dict[str, str]:
    models = dict(defaults or DEFAULT_EMPLOYEE_MODELS)
    for employee in EMPLOYEE_NAMES:
        configured_model = values.get(employee_model_env_key(employee), "").strip()
        if configured_model:
            models[employee] = configured_model
    return models


def effective_employee_models() -> dict[str, str]:
    return employee_models_from_values(effective_config_values())


def validate_employee_models(models: dict[str, str]) -> list[str]:
    errors: list[str] = []
    for employee in EMPLOYEE_NAMES:
        if not models.get(employee, "").strip():
            errors.append(f"{employee} has no model configured")
    if models.get("devin") == models.get("quinn"):
        errors.append("devin and quinn must use different models")
    return errors


def config_status() -> ConfigStatus:
    values = effective_config_values()
    missing = tuple(key for key in REQUIRED_ENV_KEYS if not values.get(key))
    return ConfigStatus(path=config_path(), values=values, missing_required=missing)


def write_user_config(values: dict[str, str]) -> Path:
    clean_values = {
        key: value.strip()
        for key, value in values.items()
        if key in CONFIG_ENV_KEYS and value.strip()
    }
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# OPC configuration",
        "# Created by `opc setup`.",
        "",
    ]
    for key in CONFIG_ENV_KEYS:
        value = clean_values.get(key)
        if value:
            lines.append(f"{key}={value}")
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def redact_secret(value: str) -> str:
    if not value:
        return "(not set)"
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"
