# schemas.py

**Status:** MVP. First group written and tested (`tests/test_schemas.py`, 24 cases): shared building blocks, projects and joining, publishing, catching up, and the three change events. The rest are added as each feature is built.

## What it is
The definitions of every piece of data that moves between the daemon and the server: a change, a claim, a session, a context-bank entry, a live event. They're written with **Pydantic** (a library where you describe a data shape as a Python class, and it checks that incoming data matches, e.g. it rejects a claim with no target).

## Why it exists
The server and the daemon must agree exactly on what a "change" looks like. Defining it once here, and importing it in both places, means the two can't drift apart.

## The publish contract (decided)
What a daemon sends when you save a file, and the **three** answers the server can give. `sync_engine.py` (the daemon) and `relay_server/sync.py` (the server) are both built against this. Tests use a fake server that follows it, so the daemon can be built before the server exists.

**Request: `PublishChange`**
| Field | Meaning |
| --- | --- |
| `request_id` | a new UUID per publish. A retry reuses it, so the server can say "already done, here's the answer" instead of merging twice (crash-safety layer 7). |
| `path` | `"src/app.py"`, always with `/` |
| `kind` | `"write"` or `"delete"` |
| `base_version` | the project version you edited from; `None` for a brand-new file |
| `content` | the file's bytes (text normalized to `\n`); `None` for a delete. Full content, not a diff: simpler, and the server computes diffs for history. |
| `content_hash` | `hash_bytes(content)`, so the server can check nothing was damaged on the way |
| `session_id` | the agent session that made it, if known (for the feed) |

**Answer 1: `Accepted`**: it's in main.
| Field | Meaning |
| --- | --- |
| `version` | the project version your change became, e.g. 19. Your new base. |
| `summary` | one short line for the feed and the terminal: "No one else had changed it." or "Merged with Sam's change to lines 40–52 (`login()`)." |
| `merged_content` | `None` if your content went in unchanged. If the server had to merge it with someone else's change, the merged file, so your folder matches main right away. |

**Answer 2: `Conflict`**: both sides changed the same lines. Main is **not** changed; the first to arrive stays live.
| Field | Meaning |
| --- | --- |
| `conflict_id` | UUID of the conflict record (`relay_server/conflicts.py`) |
| `live_version` | the version that stays live (theirs) |
| `other` | who made the live change: name and agent |
| `regions` | each clashing spot: `start_line`, `regarding` (the function or class, e.g. `login()`), and the `base`, `mine` and `theirs` text of that spot |
| `summary` | one line: "You and Sam both changed `login()` (lines 40–44)." |

**Answer 3: `Failed`**: not merged, and not because of a conflict.
| Field | Meaning |
| --- | --- |
| `reason` | one of: `not_allowed` (your role can't publish), `too_big`, `bad_path` (outside the project, or `.relay/`), `bad_content` (hash didn't match), `unknown_base` (base version the server doesn't have), `file_held` (this file already has an open conflict), `server_error` |
| `retryable` | `True` only for `server_error`: try again later. Everything else won't fix itself by retrying. |
| `message` | a sentence for the person: "You're a Viewer on this project, so your changes can't be published." |

**`request_id` and retries:** the server stores each answer by `request_id` and gives the same one again for a retry, except `server_error`, which is never stored (nothing happened).

**Not an answer: no reply at all** (offline, timeout). That's not `Failed`: the daemon queues the change in `offline_queue.py` and retries with the same `request_id`.

`Accepted` / `Conflict` / `Failed` form a **tagged union**: each reply has a `status` field (`"accepted"`, `"conflict"`, `"failed"`) that says which shape it is. Pydantic checks it.

## Every message, by endpoint (MVP)
Each endpoint has a request shape (in) and a reply shape (out). "n/a" means there's no body: the URL says it all. Everything is JSON except file contents (`/blobs/...`), which are sent as raw bytes.

Every request carries the device's token in the `Authorization: Bearer <token>` header (not part of any schema). Errors from endpoints other than publish use FastAPI's standard `{"detail": "..."}` with a status code (403 not allowed, 404 not found). Only publish needs the richer `Failed`, because the sync engine branches on its reason.

### Shared building blocks
| Schema | Fields |
| --- | --- |
| `Person` | `name`, `agent` (e.g. "Claude Code"; `None` for a person editing by hand) |
| `FileEntry` | `path`, `hash`, `size` |

### Projects and joining (project codes for the MVP, no accounts)
| Endpoint | In | Out |
| --- | --- | --- |
| `POST /projects` (create) | `ProjectCreate`: `name`, `your_name` | `ProjectJoined`: `project_id`, `code` (e.g. `ABC123`), `device_token`, `version` |
| `POST /join` | `JoinRequest`: `code`, `your_name` | `ProjectJoined` |
| `GET /projects/{id}` | n/a | `ProjectInfo`: `id`, `name`, `code`, `version`, `members: list[Person]` |
| `GET /projects/{id}/files` (download) | n/a | `FileList`: `version`, `files: list[FileEntry]` |
| `GET /projects/{id}/blobs/{hash}` | n/a | raw bytes |

Uploading a new project's files reuses **publish** (one `PublishChange` per file, `base_version = None`), so there's no separate upload path to build and test.

### Sync
| Endpoint | In | Out |
| --- | --- | --- |
| `POST /projects/{id}/publish` | `PublishChange` | `PublishResult` = `Accepted` / `Conflict` / `Failed` (above) |
| `GET /projects/{id}/changes?since=17` | n/a | `ChangesSince`: `current_version`, `changes: list[ChangePublished]` |

### Live pushes: `WS /ws/projects/{id}`
Server → daemon only. Each is tagged by `type`; together they're `ServerEvent`.
| Event | Fields | Sent when |
| --- | --- | --- |
| `ChangePublished` | `version`, `path`, `kind`, `content_hash`, `author: Person`, `summary` | a publish is accepted |
| `ConflictOpened` | `conflict_id`, `path`, `regions`, `between: list[Person]` | a publish conflicts |
| `ConflictResolved` | `conflict_id`, `path`, `choice`, `resolved_by: Person`, `version`, `content_hash` (the decided content; `None` if it deletes the file) | someone decides |
| `SessionJoined` / `SessionEnded` | `session: SessionInfo` | an agent starts or finishes |
| `ClaimsChanged` | `path`, `claim: ClaimInfo \| None` | a claim is made, released or expires |
| `PromptShared` | `prompt: PromptInfo` | a teammate's prompt is shared (for the dashboard) |
| `ContextRecorded` | `entry: ContextEntry` | a plan or decision is saved |
| `EnvShared` | `shared_by: Person`, `include_values` | someone shares their `.env` |

### Conflicts
| Endpoint | In | Out |
| --- | --- | --- |
| `GET /projects/{id}/conflicts` | n/a | `list[ConflictInfo]`: `id`, `path`, `regions`, `between`, `status` (`open` / `resolved`), `choice`, `resolved_by` |
| `POST /conflicts/{id}/resolve` | `ResolveConflict`: `choice` (`mine` / `theirs` / `combined`), `content` (only for `combined`) | `ConflictInfo`, plus the `version` the decision became |

### Sessions and the board (agents, through the MCP tools)
| Endpoint | In | Out |
| --- | --- | --- |
| `POST /projects/{id}/sessions` (`start_session`) | `StartSession`: `task`, `agent` | `SessionInfo`: `id`, `person`, `task`, `status` (`active` / `offline` / `ended`), `started_at`, `claims: list[ClaimInfo]` |
| `POST /sessions/{id}/heartbeat` | n/a | `HeartbeatReply`: `ok` (also renews this session's claims) |
| `POST /sessions/{id}/end` (`end_session`) | `EndSession`: `summary` | `SessionInfo` |
| `GET /projects/{id}/board` (`get_board`) | n/a | `Board`: `sessions: list[SessionInfo]` |

### Claims
| Endpoint | In | Out |
| --- | --- | --- |
| `POST /sessions/{id}/claims` (`claim`) | `ClaimRequest`: `paths`, `intent` ("adding login") | `ClaimResult` = `Granted`: `claims: list[ClaimInfo]` / `Denied`: `path`, `held_by: Person`, `intent`, `expires_at` |
| `POST /sessions/{id}/release` (`release`) | `ReleaseRequest`: `paths` | `Released`: `paths` |

`ClaimInfo`: `path`, `held_by: Person`, `intent`, `expires_at`. Expired claims simply stop counting (`expires_at > now`); nothing has to delete them.

### Context bank
| Endpoint | In | Out |
| --- | --- | --- |
| `POST /projects/{id}/context` (`record`) | `RecordEntry`: `kind` (`plan` / `decision` / `outcome`), `summary`, `paths` | `ContextEntry`: `id`, `kind`, `summary`, `paths`, `by: Person`, `created_at` |
| `GET /projects/{id}/context?paths=...` (`recall`) | n/a | `list[ContextEntry]`, trimmed to the token budget |

### Shared prompt feed
| Endpoint | In | Out |
| --- | --- | --- |
| `POST /sessions/{id}/prompts` (the hook) | `SharePrompt`: `text` (already scrubbed) | `Briefing`: `text` (`""` when nothing new), `covers_until` |
| `GET /sessions/{id}/briefing` (`get_briefing`) | n/a | `Briefing` |
| `PUT /projects/{id}/prompt-sharing` (opt out / in) | `PromptSharing`: `share` (true / false) | `PromptSharing` |

**One round trip for the hook:** sharing a prompt *returns* the briefing, so the agent waits for one request, not two. The hook has to be fast.

`PromptInfo` (in `PromptShared`): `by: Person`, `text`, `created_at`.

### `.env` sharing
| Endpoint | In | Out |
| --- | --- | --- |
| `POST /projects/{id}/env` | `EnvShare`: `content` (bytes, from `env_share.build_share`), `include_values` | `EnvShared`: `shared_by`, `include_values`, `shared_at` |
| `GET /projects/{id}/env` | n/a | `EnvShare` (or 404 if nobody has shared one) |

Encrypted on the server; never in history, briefings or the feed.

### Not in the MVP (added later)
- **Accounts and sharing:** sign-in, device login, invites by email, share links, roles. Replaces `ProjectCreate` / `JoinRequest`'s project codes.
- **Conflict advice:** `AdviceRequest` / `ConflictAdvice`.
- **History:** checkpoints, undo, git export.
- **Sync mode switches:** `SyncMode` (auto_share, auto_receive).
- **Dashboard pages:** those are HTML from `pages.py`, not JSON, so they don't need schemas; the live dashboard reuses `Board` and the WebSocket events.

**About 40 small classes in all.** Write them group by group, as each feature is built: Projects + Sync + the change events first (for the sync milestone), the rest when their endpoints are built.

## Written differently from the plan
- **Bytes are plain `bytes`, not Pydantic's `Base64Bytes`.** `Base64Bytes` expects *already base64-encoded* input, so `PublishChange(content=b"...")` in Python would be rejected or garbled. Instead, every schema inherits from `Message`, whose settings keep bytes raw in Python and turn them into base64 only in JSON.
- **`Message` base class:** every schema is **frozen** (can't be changed after it's made) and **ignores unknown fields**, so an older daemon still understands a newer server that added one.
- **Hashes are checked for shape:** 64 lowercase hex characters. A truncated or mangled hash fails at the door.
- **Rules built into the shapes** (a bad message can't even be made):
  - a write has content and a hash; a delete has neither, and needs a `base_version` (you can't delete what was never synced);
  - a pushed `change_published` has a hash for a write and none for a delete;
  - only `server_error` may be `retryable`;
  - a `Conflict` has at least one region; `ConflictOpened` is between exactly two people.
- **The path isn't checked here.** A bad path must come back as `Failed(bad_path)`, the contract's answer, not as FastAPI's generic 422 "invalid request". So `sync.py` checks it.
- **`publish_result` and `server_event`** (Pydantic `TypeAdapter`s): a union isn't a class, so it has no `.model_validate_json()`. These read JSON into the right one of the three shapes: `publish_result.validate_json(text)`.
- `ConflictResolved.choice` is `mine` / `theirs` / `combined` (the agent's advice is cut from the MVP; a combined version covers it).

## Talks to
Imported by almost everything. Imports nothing else from Relay.

## Think about before coding
- ~~Full content or a diff?~~ Decided: full content (see the contract).
- ~~Deleted and renamed files?~~ Decided: `kind = "delete"`; a rename is a delete plus a write, like the watcher reports it.
