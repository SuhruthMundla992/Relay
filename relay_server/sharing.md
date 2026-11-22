# sharing.py

**Status:** MVP (invite by email and share links; Owner and Editor roles).

## What it is
Google-Docs-style sharing.

## What will go in it
- Invite by email with a role. This creates a `shares` row with status `pending`.
- Send the invite email. Supabase sends sign-in emails; for custom invite emails, a free email service such as Resend works.
- Accept an invite: status becomes `accepted`, and the project appears in the invitee's "Shared with me".
- Share links: a URL containing a random **token** (here, a long unguessable string) tied to a role. Anyone signed in who opens it joins with that role.
- Remove a person (owner only).

## Think about before coding
- Someone is invited at an email they haven't signed up with yet. How does the pending invite attach to their account when they do? (Match on email the first time they sign in, in auth.py.)
- Share links should be revocable (the owner can switch them off).
