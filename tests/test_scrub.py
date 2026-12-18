"""Tests for relay_core/scrub.py. See test_scrub.md."""

import pytest

from relay_core.scrub import REMOVED, scrub

# Made-up secrets, in the real formats. None of these work anywhere.
FAKE = {
    "anthropic": "sk-ant-api03-Xy7Qw2Lm9Pz4Rt6Vb8Nc1Kd3Fg5Hj7Kl9Mn",
    "openai": "sk-proj-4fGh7Jk9Lm2Np5Qr8St1Uv3Wx6Yz0Ab",
    "stripe": "sk_live_51HxQwErTyUiOpAsDfGh",
    "github": "ghp_a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
    "github_pat": "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyzABCDEF",
    "aws": "AKIAIOSFODNN7EXAMPLE",
    "google": "AIzaSyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
    "slack": "xoxb-123456789012-abcdefABCDEF",
    "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoiYW5vbiJ9.dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk",
}


@pytest.mark.parametrize("name", sorted(FAKE))
def test_known_key_formats_are_removed(name):
    found = scrub(f"use this key {FAKE[name]} for the requests")
    assert found.text == f"use this key {REMOVED} for the requests" and found.removed == 1


def test_values_from_the_env_file_are_removed_everywhere():
    found = scrub("connect with hunter2-db-pass, then retry with hunter2-db-pass", ["hunter2-db-pass", "1", "true"])
    assert found.text == f"connect with {REMOVED}, then retry with {REMOVED}" and found.removed == 2


def test_short_env_values_are_not_removed_everywhere():
    text = "set DEBUG to true and use port 8000"
    assert scrub(text, ["true", "8000", "1", ""]).text == text


def test_an_env_value_inside_another_is_handled_once():
    found = scrub("the url is abc-secret-value-xyz", ["secret-value", "abc-secret-value-xyz"])
    assert found.text == f"the url is {REMOVED}" and found.removed == 1


def test_a_private_key_block_is_removed_in_full():
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA1\nabc\n-----END RSA PRIVATE KEY-----"
    found = scrub(f"deploy with\n{key}\nthanks")
    assert found.text == f"deploy with\n{REMOVED}\nthanks"
    # Cut off before its end: everything after BEGIN goes.
    assert scrub("key: -----BEGIN PRIVATE KEY-----\nMIIEow...").text == f"key: {REMOVED}"


def test_a_connection_strings_password_is_removed():
    found = scrub("the db is postgresql://postgres:My$ecretPw@db.abc.supabase.co:5432/postgres")
    assert found.text == f"the db is postgresql://postgres:{REMOVED}@db.abc.supabase.co:5432/postgres"
    assert found.removed == 1


@pytest.mark.parametrize("text, kept", [
    ("password=hunter22 and then log in", "password="),
    ('API_KEY: "q1w2e3r4t5"', 'API_KEY: "'),
    ("my password is hunter22, please use it", "my password is "),
    ("SECRET_TOKEN = abcd1234", "SECRET_TOKEN = "),
])
def test_values_after_secret_words_are_removed(text, kept):
    found = scrub(text)
    assert found.text.startswith(kept + REMOVED) and found.removed == 1


def test_long_random_strings_are_removed():
    found = scrub("the webhook secret is whsec_9fK2mQ7xL4pR8tV1nB6cZ3")
    assert REMOVED in found.text and found.removed == 1
    assert scrub("token 7Fq9Zx2LmP4Rt8Vb1Nc6Kd3Gh5Jw0Ys").removed == 1


@pytest.mark.parametrize("text", [
    "fix the login bug in src/relay_server/migrations/009_prompts.sql",
    "revert commit 1a6329a and cd1a04d0b7e1f6c2a9d8e7f6c5b4a3928170e6d5",
    "session a3f9c2d1-4b5e-4f6a-8b7c-9d0e1f2a3b4c ended",
    "rename test_a_teammate_confirms_a_fact_once to test_confirming",
    "the my-cool-app-2026-edition package",
    "write handleOAuth2CallbackForGoogleSignIn",
    "use https://github.com/SuhruthMundla992/Relay/pull/12 for context",
    "Add Google sign-in to auth.py: a /login/google route. Won't touch the email login.",
    "date it 20261217 or 2026_12_17_103000",
])
def test_ordinary_prompts_are_unchanged(text):
    found = scrub(text)
    assert found.text == text and found.removed == 0


def test_an_already_removed_secret_isnt_counted_twice():
    found = scrub(f"api_key={FAKE['openai']}")
    assert found.text == f"api_key={REMOVED}" and found.removed == 1


def test_several_secrets_are_all_counted():
    found = scrub(f"{FAKE['aws']} and {FAKE['github']} and postgres://u:pw1234@h/db", ["not-in-the-text-at-all"])
    assert found.removed == 3 and found.text.count(REMOVED) == 3
