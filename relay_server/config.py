"""Server settings from environment variables. See planning/plan/relay_server/config.md."""

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from relay_server.vault import Vault, read_key

ENV_FILE = Path(__file__).parent.parent / ".env"  # found wherever the server is started from
ENCRYPTED = ("require", "verify-ca", "verify-full")
THIS_COMPUTER = ("127.0.0.1", "localhost", "::1")


class Settings(BaseSettings):
    """Real environment variables win over .env. Never printed in errors: they hold secrets."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True)

    database_url: SecretStr = Field(validation_alias="DATABASE_URL")
    # Act as this database login after connecting (SET ROLE). Tests use "relay_app", so the server's code
    # runs with exactly the rights a real server has. A real server logs in as relay_app and leaves it unset.
    database_role: str | None = Field(None, validation_alias="RELAY_DB_ROLE")
    # Seals (encrypts) files and prompts before they're saved: `relay-server make-key`. Required outside dev mode.
    data_key: SecretStr | None = Field(None, validation_alias="RELAY_DATA_KEY")
    old_data_keys: SecretStr | None = Field(None, validation_alias="RELAY_OLD_DATA_KEYS")  # comma-separated
    dev_mode: bool = Field(False, validation_alias="RELAY_DEV_MODE")  # joining with project codes
    # Where the server listens. The default is this computer only; a hosted server sets 0.0.0.0.
    host: str = Field("127.0.0.1", validation_alias="RELAY_HOST")
    # Google sign-in goes through Supabase Auth. Both empty: sign-in is off.
    # The anon key is public by design (it ships in every Supabase web page); it is not the service key.
    supabase_url: str | None = Field(None, validation_alias="SUPABASE_URL")
    supabase_anon_key: str | None = Field(None, validation_alias="SUPABASE_ANON_KEY")

    # Hosting. Fly.io sets FLY_APP_NAME itself; then the public address is https://<name>.fly.dev unless
    # RELAY_PUBLIC_URL says otherwise (say, your own domain), and Fly's proxy names each visitor's address.
    fly_app: str | None = Field(None, validation_alias="FLY_APP_NAME")
    public_url_setting: str | None = Field(None, validation_alias="RELAY_PUBLIC_URL")
    # The folder holding the Relay package (.whl) that laptops install from this server. Unset: none offered.
    downloads: Path | None = Field(None, validation_alias="RELAY_DOWNLOADS")

    # The Google accounts (comma-separated emails) that may open the operator's dev page. Empty: nobody.
    admin_emails: str = Field("", validation_alias="RELAY_ADMIN_EMAILS")

    @property
    def vault(self) -> Vault | None:
        if self.data_key is None:
            return None
        old = self.old_data_keys.get_secret_value().split(",") if self.old_data_keys else []
        return Vault(read_key(self.data_key.get_secret_value()), tuple(read_key(k) for k in old if k.strip()))

    @field_validator("data_key", "old_data_keys")
    @classmethod
    def _real_keys(cls, value: SecretStr | None) -> SecretStr | None:
        text = value.get_secret_value().strip() if value else ""
        for key in text.split(","):
            if key.strip():
                read_key(key)  # raises a ValueError that doesn't show it
        return SecretStr(text) if text else None

    @property
    def public_url(self) -> str | None:
        """This server's address as people outside reach it, or None (then it's read from each request)."""
        if self.public_url_setting:
            return self.public_url_setting
        return f"https://{self.fly_app}.fly.dev" if self.fly_app else None

    @field_validator("downloads", mode="before")
    @classmethod
    def _no_blank_folder(cls, value):
        # An empty RELAY_DOWNLOADS would otherwise mean "the folder the server started in".
        return None if value is None or not str(value).strip() else value

    @field_validator("fly_app")
    @classmethod
    def _fly_name(cls, value: str | None) -> str | None:
        value = (value or "").strip() or None
        if value is not None and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", value):
            raise ValueError("FLY_APP_NAME must be a Fly app name: lowercase letters, digits and dashes")
        return value

    @field_validator("public_url_setting")
    @classmethod
    def _public_address(cls, value: str | None) -> str | None:
        # It's written into the install scripts and the Get Relay page, so it must be a plain https address.
        value = (value or "").strip().rstrip("/") or None
        if value is None:
            return None
        parts = urlsplit(value)
        local = parts.hostname in THIS_COMPUTER
        if (not parts.hostname or not (parts.scheme == "https" or (parts.scheme == "http" and local))
                or re.search(r"[\s\"'<>`$;\\]", value) or parts.query or parts.fragment):
            raise ValueError("RELAY_PUBLIC_URL must be an https address like https://relay.example.com")
        return value

    @property
    def admins(self) -> set[str]:
        return {e.strip().lower() for e in self.admin_emails.split(",") if e.strip()}

    @property
    def google_sign_in(self) -> bool:
        return bool(self.supabase_url and self.supabase_anon_key)

    @model_validator(mode="after")
    def _dev_mode_only_on_this_computer(self) -> "Settings":
        # Dev mode lets anyone with a project code join without an account: never on a server others can reach.
        if self.dev_mode and self.host.strip() not in THIS_COMPUTER:
            raise ValueError(f"RELAY_DEV_MODE is on but RELAY_HOST is {self.host}: dev mode lets anyone with a "
                             "project code join without signing in, so it only runs on this computer "
                             "(RELAY_HOST=127.0.0.1). Turn dev mode off to listen beyond this computer.")
        return self

    @field_validator("database_role")
    @classmethod
    def _plain_role_name(cls, value: str | None) -> str | None:
        value = (value or "").strip() or None
        if value is not None and not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", value):
            raise ValueError("RELAY_DB_ROLE must be a plain login name, like relay_app")
        return value

    @field_validator("supabase_url", "supabase_anon_key")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("supabase_url")
    @classmethod
    def _supabase_over_https(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if not parts.hostname or (parts.scheme != "https" and not local):
            raise ValueError("SUPABASE_URL must be your project's https address, like https://abc.supabase.co")
        return value.rstrip("/")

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
