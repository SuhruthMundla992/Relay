"""The operator's dev page data: usage, activity, storage and speed. See plan/relay_server/admin.md.

Only for the Google accounts listed in RELAY_ADMIN_EMAILS. Anyone else, signed in or not, gets 404,
as if the route didn't exist. It shows counts, names and times only: never a file's contents, a file
path or a prompt's text, because people's code and prompts are confidential, even from the operator.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.schemas import AdminStats
from relay_server.auth import SignedInAccount, account_for_token, bearer_token

STORAGE_LIMIT = 500 * 1024 * 1024  # bytes: the database size on Supabase's free plan
RECENT = 25  # events shown in "Recent activity"

router = APIRouter()


async def operator(request: Request) -> SignedInAccount:
    """The signed-in operator, or 404 for everyone else (so the page's existence isn't given away)."""
    admins = request.app.state.settings.admins
    token = bearer_token(request)
    account = await account_for_token(request.app.state.db, token) if token and admins else None
    if account is None or account.email.strip().lower() not in admins:
        raise HTTPException(404, "Not Found")
    return account


@router.get("/admin/stats")
async def stats(request: Request, _: SignedInAccount = Depends(operator)) -> AdminStats:
    db, monitor, hub = request.app.state.db, request.app.state.monitor, request.app.state.hub
    async with db.connection() as conn:
        totals = await conn.fetchrow(
            """SELECT
                 (SELECT count(*) FROM accounts) AS accounts,
                 (SELECT count(*) FROM accounts WHERE created_at > now() - interval '7 days') AS new_accounts_7d,
                 (SELECT count(*) FROM projects) AS projects,
                 (SELECT count(*) FROM projects WHERE created_at > now() - interval '7 days') AS new_projects_7d,
                 (SELECT count(*) FROM members) AS members,
                 (SELECT count(*) FROM devices) AS laptops,
                 (SELECT count(*) FROM sessions
                   WHERE ended_at IS NULL AND last_seen > now() - interval '4 minutes') AS agents_now,
                 (SELECT count(*) FROM join_requests WHERE status = 'waiting') AS waiting_joins,
                 (SELECT count(*) FROM conflicts WHERE status = 'open') AS open_conflicts,
                 (SELECT count(*) FROM changes WHERE created_at > now() - interval '24 hours') AS syncs_24h,
                 (SELECT count(*) FROM prompts WHERE created_at > now() - interval '24 hours') AS prompts_24h,
                 (SELECT count(*) FROM notes WHERE created_at > now() - interval '24 hours') AS notes_24h,
                 (SELECT count(*) FROM account_tokens WHERE created_at > now() - interval '24 hours') AS sign_ins_24h,
                 pg_database_size(current_database()) AS database_bytes""")
        hourly = await conn.fetch(
            """SELECT h.hour, count(c.version) AS syncs
               FROM generate_series(date_trunc('hour', now()) - interval '23 hours', date_trunc('hour', now()),
                                    interval '1 hour') AS h(hour)
               LEFT JOIN changes c ON c.created_at >= h.hour AND c.created_at < h.hour + interval '1 hour'
               GROUP BY h.hour ORDER BY h.hour""")
        tables = await conn.fetch(
            """SELECT c.relname AS name, pg_total_relation_size(c.oid) AS bytes
               FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = current_schema() AND c.relkind = 'r'
               ORDER BY bytes DESC LIMIT 8""")
        projects = await conn.fetch(
            """SELECT p.name, a.name AS owner, p.created_at, p.current_version AS versions,
                      (SELECT count(*) FROM members m WHERE m.project_id = p.id) AS people,
                      (SELECT count(*) FROM devices d JOIN members m ON m.id = d.member_id
                        WHERE m.project_id = p.id) AS laptops,
                      (SELECT max(c.created_at) FROM changes c WHERE c.project_id = p.id) AS last_sync,
                      (SELECT coalesce(sum(octet_length(b.content)), 0) FROM blobs b
                        WHERE b.project_id = p.id) AS stored_bytes
               FROM projects p LEFT JOIN accounts a ON a.id = p.owner
               ORDER BY coalesce((SELECT max(c.created_at) FROM changes c WHERE c.project_id = p.id),
                                 p.created_at) DESC
               LIMIT 50""")
        recent = await conn.fetch(
            """SELECT * FROM (
                 SELECT created_at AS at, 'Signed up' AS what, name AS who, '' AS project FROM accounts
                 UNION ALL
                 SELECT p.created_at, 'Made a project', coalesce(a.name, ''), p.name
                   FROM projects p LEFT JOIN accounts a ON a.id = p.owner
                 UNION ALL
                 SELECT j.created_at, 'Asked to join', j.name, p.name
                   FROM join_requests j JOIN projects p ON p.id = j.project_id
                 UNION ALL
                 SELECT j.decided_at, CASE j.status WHEN 'approved' THEN 'Was let in' ELSE 'Was turned down' END,
                        j.name, p.name
                   FROM join_requests j JOIN projects p ON p.id = j.project_id WHERE j.decided_at IS NOT NULL
                 UNION ALL
                 SELECT s.started_at, 'Started ' || s.agent, m.name, p.name
                   FROM sessions s JOIN members m ON m.id = s.member_id JOIN projects p ON p.id = s.project_id
               ) events ORDER BY at DESC LIMIT $1""", RECENT)
    return AdminStats(
        server={"started": monitor.started, "uptime_seconds": round(monitor.uptime()),
                "laptops_connected": hub.connected_total()},
        totals=dict(totals), storage_limit_bytes=STORAGE_LIMIT,
        syncs_by_hour=[dict(r) for r in hourly], biggest_tables=[dict(r) for r in tables],
        projects=[dict(r) for r in projects], recent=[dict(r) for r in recent],
        requests=monitor.summary(), errors=list(monitor.errors))
