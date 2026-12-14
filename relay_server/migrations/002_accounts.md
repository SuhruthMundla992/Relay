# 002_accounts.sql

**Status:** Written and tested (Dec 13, 2026). Run it on Supabase after `001_initial.sql`.

## What it adds
| Table / column | Holds |
| --- | --- |
| `accounts` | one row per person who signed in with Google: Supabase's user id (`auth_id`), email, name |
| `account_tokens` | one row per signed-in computer; only the SHA-256 of the token |
| `projects.owner` | the account that made the project; only they accept or decline join requests |
| `members.account_id` | which account a member is. One member per account per project, so a second laptop is the same person |
| `join_requests` | a join code only asks. `waiting`, then `approved` (with the new member) or `declined`. The asker's laptop collects its token with its own account token, so nobody else can use their approval |

Projects made with plain codes (`dev_mode`) have no owner and no accounts; they keep working.

## Running it
Paste it into Supabase's SQL editor, or run it with `psql`. The tests run it on a throwaway schema, after 001.
