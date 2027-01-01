"""Read local database settings with process environment overrides."""

from os import environ
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
DATABASE_KEYS = (
    "NEXORA_ORACLE_DSN", "NEXORA_ORACLE_USER", "NEXORA_ORACLE_PASSWORD",
    "NEXORA_MYSQL_HOST", "NEXORA_MYSQL_PORT", "NEXORA_MYSQL_DATABASE", "NEXORA_MYSQL_USER", "NEXORA_MYSQL_PASSWORD",
)


def database_settings(path: Path = ENV_PATH) -> dict[str, str]:
    settings = {}
    try:
        contents = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        contents = ""
    for line in contents.splitlines():
        name, separator, value = line.partition("=")
        name = name.strip()
        if not separator or name not in DATABASE_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        settings[name] = value
    settings.update({name: environ[name] for name in DATABASE_KEYS if name in environ})
    return settings


def required_setting(name: str, settings: dict[str, str]) -> str:
    value = settings.get(name)
    if not value or not value.strip():
        raise ValueError(f"Set {name} in the project .env or process environment before connecting")
    return value
