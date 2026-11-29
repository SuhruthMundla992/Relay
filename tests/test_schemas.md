# test_schemas.py

**Status:** MVP. Written for the first group; all 24 pass.

Checks that every message survives the trip to JSON and back, that the rules built into the shapes reject bad messages, and that replies are read into the right shape.

## Cases covered
**Bytes and JSON**
- File content with odd bytes (`\r\n`, `\x00`, `\xff`) survives a JSON round trip exactly.
- In JSON, bytes appear as base64 text.

**PublishChange rules**
- A new file has no base version.
- A write needs content; a delete has none; you can't delete a never-synced file.
- An unknown `kind` (a typo like `"wrtie"`) is refused.
- A hash must look like a hash.
- Messages can't be changed after they're made.

**The three answers**
- `Accepted` (with and without `merged_content`), `Conflict` and `Failed` are each read back as the right shape from JSON.
- A conflict has at least one region.
- Only `server_error` is retryable.
- An unknown `status` is refused.
- `sync_engine` can branch on the reply with `match`.
- Extra fields from a newer server are ignored.

**Live pushes and catching up**
- A pushed `change_published` is read back with its author.
- A pushed delete has no hash; a write must have one.
- An unknown event `type` is refused.
- Catching up returns the same change shape as the live push.

**Projects**
- A file list survives a round trip; empty names are refused.
