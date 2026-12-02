"""Server settings from environment variables. See plan/relay_server/config.md."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).parent.parent / ".env"  # found wherever the server is started from
ENCRYPTED = ("require", "verify-ca", "verify-full")


class Settings(BaseSettings):
    """Real environment variables win over .env. Never printed in errors: they hold secrets."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True)

    database_url: SecretStr = Field(validation_alias="DATABASE_URL")
    dev_mode: bool = Field(False, validation_alias="RELAY_DEV_MODE")  # joining with project codes

    @field_validator("database_url")
    @classmethod
    def _usable_and_encrypted(cls, value: SecretStr) -> SecretStr:
        url = value.get_secret_value().strip()
        if not url:
            raise ValueError("DATABASE_URL is empty: paste your database address into .env")
        try:
            parts = urlsplit(url)
            parts.port  # reading it checks it's a number
            ok = parts.scheme in ("postgresql", "postgres") and bool(parts.hostname)
        except ValueError:
            ok = False
        if not ok:
            raise ValueError("DATABASE_URL isn't a valid address (a symbol in the password can break it)") from None
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if not local and parse_qs(parts.query).get("sslmode", [""])[-1] not in ENCRYPTED:
            raise ValueError("add ?sslmode=require to the end of DATABASE_URL, so the connection is encrypted")
        return SecretStr(url)
