# 014_sealed_data.sql

Room for sealed (encrypted) file contents and prompt text. The why and how: `plan/relay_server/vault.md`.

- `blobs.key_id`: which key sealed the content; empty means it's saved as it is. `size` stays the file's real size, so 001's rule that it equals the stored length now holds only for unsealed rows.
- `prompts.sealed_text` and `prompts.key_id`: a shared prompt's text is in `text` or in `sealed_text`, never both.
- `conflicts.regions` is emptied: it held the clashing lines as plain text and nothing read it. Both whole files are in `blobs`.

The migration seals nothing: the database never has the key. The server does it the next time it starts.

## Running it on the real database
1. Stop the server.
2. Run `relay-server make-key`, and copy the key to a password manager.
3. Run this file in Supabase's SQL editor.
4. Start the new server. It seals what's already there.
5. If there was real data before, run `VACUUM FULL relay.blobs, relay.prompts, relay.publish_replies, relay.conflicts;` in the SQL editor: Postgres keeps old row versions on disk for a while. Supabase's older backups still hold the readable text until they expire.
