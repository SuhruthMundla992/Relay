"""Tests for relay_core/schemas.py. See planning/plan/tests/test_schemas.md."""

import uuid

import pytest
from pydantic import ValidationError

from relay_core.hashing import hash_bytes
from relay_core.schemas import (
    Accepted,
    ChangePublished,
    ChangesSince,
    Conflict,
    ConflictRegion,
    Failed,
    FailReason,
    FileEntry,
    FileList,
    Person,
    ProjectCreate,
    PublishChange,
    publish_result,
    server_event,
)

DATA = b"x = 1\r\n\x00\xff odd bytes"
H = hash_bytes(DATA)
SAM = Person(name="Sam", agent="Claude Code")


def write(**overrides):
    fields = dict(request_id=uuid.uuid4(), path="src/app.py", kind="write",
                  base_version=17, content=DATA, content_hash=H)
    fields.update(overrides)
    return PublishChange(**fields)


def region():
    return ConflictRegion(start_line=40, regarding="login()", base="a\n", mine="b\n", theirs="c\n")


# --- Bytes and JSON ---

def test_bytes_survive_a_json_round_trip():
    change = write()
    again = PublishChange.model_validate_json(change.model_dump_json())
    assert again == change and again.content == DATA


def test_bytes_are_base64_in_json():
    assert '"content":"eCA9IDEN' in write().model_dump_json()  # base64 text, not raw bytes


# --- PublishChange rules ---

def test_new_file_has_no_base():
    assert write(base_version=None).base_version is None


def test_write_needs_content():
    with pytest.raises(ValidationError):
        write(content=None, content_hash=None)


def test_delete_has_no_content():
    delete = write(kind="delete", content=None, content_hash=None)
    assert delete.kind == "delete"
    with pytest.raises(ValidationError):
        write(kind="delete")


def test_cant_delete_a_never_synced_file():
    with pytest.raises(ValidationError):
        write(kind="delete", content=None, content_hash=None, base_version=None)


def test_unknown_kind_is_refused():
    with pytest.raises(ValidationError):
        write(kind="wrtie")


def test_hash_must_look_like_a_hash():
    with pytest.raises(ValidationError):
        write(content_hash="not-a-hash")


def test_messages_cant_be_changed():
    change = write()
    with pytest.raises(ValidationError):
        change.path = "other.py"


# --- The three answers ---

def test_reading_an_accepted_reply():
    reply = publish_result.validate_json(
        Accepted(version=19, summary="No one else had changed it.").model_dump_json())
    assert isinstance(reply, Accepted) and reply.version == 19 and reply.merged_content is None


def test_reading_a_merged_reply():
    sent = Accepted(version=19, summary="Merged with Sam's change.", merged_content=DATA)
    reply = publish_result.validate_json(sent.model_dump_json())
    assert reply.merged_content == DATA


def test_reading_a_conflict_reply():
    sent = Conflict(conflict_id=uuid.uuid4(), live_version=18, other=SAM,
                    regions=[region()], summary="You and Sam both changed login().")
    reply = publish_result.validate_json(sent.model_dump_json())
    assert isinstance(reply, Conflict) and reply.regions[0].regarding == "login()"


def test_a_conflict_has_at_least_one_region():
    with pytest.raises(ValidationError):
        Conflict(conflict_id=uuid.uuid4(), live_version=18, other=SAM, regions=[], summary="")


def test_reading_a_failed_reply():
    sent = Failed(reason=FailReason.NOT_ALLOWED, retryable=False, message="You're a Viewer.")
    reply = publish_result.validate_json(sent.model_dump_json())
    assert isinstance(reply, Failed) and reply.reason is FailReason.NOT_ALLOWED


def test_only_server_errors_are_retryable():
    assert Failed(reason=FailReason.SERVER_ERROR, retryable=True, message="try later").retryable
    with pytest.raises(ValidationError):
        Failed(reason=FailReason.TOO_BIG, retryable=True, message="")
    with pytest.raises(ValidationError):
        Failed(reason=FailReason.SERVER_ERROR, retryable=False, message="")


def test_unknown_status_is_refused():
    with pytest.raises(ValidationError):
        publish_result.validate_json('{"status": "maybe", "version": 3}')


def test_sync_engine_can_branch_on_the_reply():
    def handle(reply):
        match reply:
            case Accepted():
                return "accepted"
            case Conflict():
                return "conflict"
            case Failed():
                return "failed"

    assert handle(publish_result.validate_json('{"status":"accepted","version":2,"summary":"ok"}')) == "accepted"


def test_new_fields_from_a_newer_server_are_ignored():
    reply = publish_result.validate_json('{"status":"accepted","version":2,"summary":"ok","shiny":1}')
    assert isinstance(reply, Accepted)


# --- Live pushes and catching up ---

def test_reading_a_pushed_change():
    sent = ChangePublished(version=19, path="app.py", kind="write", content_hash=H, author=SAM, summary="")
    event = server_event.validate_json(sent.model_dump_json())
    assert isinstance(event, ChangePublished) and event.author.agent == "Claude Code"


def test_a_pushed_delete_has_no_hash():
    ChangePublished(version=19, path="old.py", kind="delete", content_hash=None, author=SAM, summary="")
    with pytest.raises(ValidationError):
        ChangePublished(version=19, path="old.py", kind="delete", content_hash=H, author=SAM, summary="")
    with pytest.raises(ValidationError):
        ChangePublished(version=19, path="app.py", kind="write", content_hash=None, author=SAM, summary="")


def test_unknown_event_type_is_refused():
    with pytest.raises(ValidationError):
        server_event.validate_json('{"type": "party_started"}')


def test_catching_up_uses_the_same_change_shape():
    change = ChangePublished(version=18, path="a.py", kind="write", content_hash=H, author=SAM, summary="")
    reply = ChangesSince.model_validate_json(
        ChangesSince(current_version=18, changes=[change]).model_dump_json())
    assert reply.changes == [change]


# --- Projects ---

def test_file_list():
    files = FileList(version=3, files=[FileEntry(path="a.py", hash=H, size=10)])
    assert FileList.model_validate_json(files.model_dump_json()) == files


def test_empty_names_are_refused():
    with pytest.raises(ValidationError):
        ProjectCreate(name="", your_name="Alex")
