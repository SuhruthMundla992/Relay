# accounts.py

**Status:** Written and tested (`tests/test_accounts.py`). Needs `002_accounts.sql`.

## What it is
Google sign-in (through Supabase Auth), projects owned by an account, and joining by asking the owner. Replaces the plain codes of `dev_mode` for anyone else using Relay (decided Dec 2, 2026).

## Routes
| Route | Who | What |
| --- | --- | --- |
| `GET /sign-in` | anyone | Is Google sign-in on, and Supabase's address and anon key (public by design) |
| `POST /sign-in` | anyone | Supabase's access token -> asks Supabase who it is -> `accounts` row -> a new account token |
| `POST /sign-out` | account | Forgets this computer's account token |
| `GET /me` | account | Your projects (and which you own), and who is asking to join yours |
| `POST /account/projects` | account | A new project you own; your laptop's device token |
| `POST /account/join` | account | A code only asks: `waiting`. Already a member (another laptop): `joined` straight away |
| `GET /account/join/{id}` | the asker | `waiting`, `declined`, or `joined` with a device token for this laptop |
| `POST /account/requests/{id}` | the owner | Accept or decline. Accepting adds the member; the first answer stands |

## Decisions
- **Ask Supabase, don't read the token ourselves.** `GET {SUPABASE_URL}/auth/v1/user` works whichever way the project signs tokens and catches revoked ones. Only Google accounts with an email count.
- **Two kinds of token.** Account tokens (who you are) and device tokens (one laptop in one project) are separate tables; one never works as the other. Both are stored only as SHA-256 hashes.
- **Owner-only decisions,** under the project's row lock, so a decision and a join take turns.
- **Wrong codes are counted per account:** 8 in a minute, then that account waits; others aren't affected.
- **Routes about a request aren't under `/projects/{project_id}`,** because those are for members' laptops and always check `project_member`.
- Projects made with plain codes have no owner, so asking to join one is refused with a reason.
