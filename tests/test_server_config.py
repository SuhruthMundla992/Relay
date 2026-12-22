"""Tests for relay_server/config.py. See planning/plan/tests/test_server_config.md."""

import pytest
from pydantic import ValidationError

from relay_server.config import Settings

GOOD = "postgresql://user:hunter2@db.example:5432/postgres?sslmode=require"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("RELAY_DEV_MODE", raising=False)


def load(env_file=None):
    return Settings(_env_file=env_file)


def env_file(tmp_path, text):
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_reads_the_env_file_and_ignores_the_rest(tmp_path):
    s = load(env_file(tmp_path, f"DATABASE_URL= {GOOD} \nRELAY_DEV_MODE=true\nTEST_DATABASE_URL=x\nSUPABASE_URL=\n"))
    assert s.database_url.get_secret_value() == GOOD and s.dev_mode is True


def test_a_real_environment_variable_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", GOOD.replace("db.example", "other.example"))
    s = load(env_file(tmp_path, f"DATABASE_URL={GOOD}\n"))
    assert "other.example" in s.database_url.get_secret_value()


def test_dev_mode_is_off_unless_asked_for(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", GOOD)
    assert load().dev_mode is False


def test_a_missing_address_is_refused():
    with pytest.raises(ValidationError):
        load()


@pytest.mark.parametrize("url", [
    "", "   ", "hello", "https://db.example?sslmode=require", "postgresql://?sslmode=require",
    "postgresql://user:hunter2/x@db.example:5432/postgres?sslmode=require",  # a "/" in the password
])
def test_bad_addresses_are_refused_without_showing_the_password(monkeypatch, url):
    monkeypatch.setenv("DATABASE_URL", url)
    with pytest.raises(ValidationError) as e:
        load()
    assert "hunter2" not in str(e.value)


@pytest.mark.parametrize("query", ["", "?sslmode=disable", "?sslmode=prefer"])
def test_an_unencrypted_remote_database_is_refused(monkeypatch, query):
    monkeypatch.setenv("DATABASE_URL", GOOD.replace("?sslmode=require", query))
    with pytest.raises(ValidationError, match="sslmode=require") as e:
        load()
    assert "hunter2" not in str(e.value)


def test_a_database_on_this_laptop_needs_no_encryption(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@localhost:5432/relay")
    assert load().database_url


def test_printing_settings_hides_the_password(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", GOOD)
    assert "hunter2" not in repr(load()) + str(load())
