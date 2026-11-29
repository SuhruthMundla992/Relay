"""Tests for relay_cli/config.py. See test_config.md."""

import json
import logging
import os
import subprocess
import sys

import pytest

from relay_cli import config


# --- load / save ---

def test_missing_file_gives_the_default(tmp_path):
    assert config.load(tmp_path, "settings.json", {"mode": "live"}) == {"mode": "live"}


def test_default_is_a_fresh_copy(tmp_path):
    default = {"files": []}
    loaded = config.load(tmp_path, "settings.json", default)
    loaded["files"].append("x")
    assert default == {"files": []}


def test_save_then_load(tmp_path):
    config.save(tmp_path, "settings.json", {"mode": "review", "project": "abc"})
    assert config.load(tmp_path, "settings.json", {}) == {"mode": "review", "project": "abc"}


def test_saved_file_is_readable_json(tmp_path):
    config.save(tmp_path, "settings.json", {"b": 1, "a": 2})
    text = (tmp_path / ".relay" / "settings.json").read_text(encoding="utf-8")
    assert text == '{\n  "a": 2,\n  "b": 1\n}\n'  # indented, keys sorted


def test_save_overwrites_state_not_history(tmp_path):
    config.save(tmp_path, "settings.json", {"mode": "live"})
    config.save(tmp_path, "settings.json", {"mode": "review"})
    assert config.load(tmp_path, "settings.json", {}) == {"mode": "review"}


def test_damaged_file_is_kept_and_starts_fresh(tmp_path, caplog):
    path = tmp_path / ".relay" / "bases.json"
    path.parent.mkdir()
    path.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert config.load(tmp_path, "bases.json", {}) == {}
    assert not path.exists()
    kept = list(path.parent.glob("bases.json.broken-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{not json"
    assert "damaged" in caplog.text


def test_file_that_isnt_utf8_counts_as_damaged(tmp_path):
    path = tmp_path / ".relay" / "bases.json"
    path.parent.mkdir()
    path.write_bytes(b"\xff\xfe\x00")
    assert config.load(tmp_path, "bases.json", {}) == {}


@pytest.mark.parametrize("name", ["", "../x.json", "a/b.json", "a\\b.json", ".hidden"])
def test_odd_names_are_refused(tmp_path, name):
    with pytest.raises(ValueError):
        config.save(tmp_path, name, {})


def test_no_temp_files_left_behind(tmp_path):
    for i in range(5):
        config.save(tmp_path, "settings.json", {"n": i})
    assert list((tmp_path / ".relay" / "tmp").iterdir()) == []


# --- Login ---

def test_not_logged_in(tmp_path):
    assert config.load_login(home=tmp_path) is None


def test_login_round_trip(tmp_path):
    config.save_login("tok123", "https://relay.example", home=tmp_path)
    assert config.load_login(home=tmp_path) == {"token": "tok123", "server_url": "https://relay.example"}
    assert (tmp_path / ".relay" / "login.json").exists()


@pytest.mark.skipif(os.name == "nt", reason="file modes are a macOS/Linux thing")
def test_login_file_is_private(tmp_path):
    config.save_login("tok", "https://x", home=tmp_path)
    assert (tmp_path / ".relay" / "login.json").stat().st_mode & 0o777 == 0o600


# --- One daemon per folder ---

def test_no_daemon_running(tmp_path):
    assert config.running_daemon(tmp_path) is None


def test_claim_records_the_daemon(tmp_path):
    token = config.claim_daemon(tmp_path, port=8765)
    info = config.running_daemon(tmp_path)
    assert info["pid"] == os.getpid() and info["port"] == 8765 and info["token"] == token
    assert len(token) == 32


def test_second_daemon_refuses_to_start(tmp_path):
    config.claim_daemon(tmp_path, port=8765)
    with pytest.raises(config.DaemonAlreadyRunning):
        config.claim_daemon(tmp_path, port=9999)


def test_leftover_from_a_crash_is_not_running(tmp_path):
    # A process that has already finished stands in for a daemon that crashed.
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    config.save(tmp_path, "daemon.json", {"pid": proc.pid, "port": 1, "token": "x"})
    assert config.running_daemon(tmp_path) is None
    config.claim_daemon(tmp_path, port=8765)  # so a new daemon can start


def test_release_removes_the_claim(tmp_path):
    config.claim_daemon(tmp_path, port=8765)
    config.release_daemon(tmp_path)
    assert config.running_daemon(tmp_path) is None
    config.release_daemon(tmp_path)  # releasing twice is fine


def test_damaged_daemon_file_is_not_running(tmp_path):
    config.save(tmp_path, "daemon.json", {"pid": "not a number"})
    assert config.running_daemon(tmp_path) is None
