"""Who is in a project, and the owner's controls: remove a member, revoke a laptop, leave, delete the project.
See planning/plan/relay_server/people.md.

Every route is for a member of the project (their laptop's key, like every project route). What only the
owner may do is checked here: removing someone, revoking someone else's laptop, and deleting the project.
Taking someone out ends their laptops' keys and their agents' sessions at once, and closes their live
connections. Their past work keeps their name: the member row stays, marked removed.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.schemas import DeleteProject, Done, Laptop, People, PersonInProject
from relay_server.auth import Member, project_member
from relay_server.db import Database

router = APIRouter()


async def _owner_account(conn, project_id: UUID) -> UUID | None:
    return await conn.fetchval("SELECT owner FROM projects WHERE id = $1", project_id)


async def _is_owner(conn, member: Member) -> bool:
    return bool(await conn.fetchval(
        """SELECT p.owner IS NOT NULL AND p.owner = m.account_id
           FROM members m JOIN projects p ON p.id = m.project_id WHERE m.id = $1""", member.id))


async def _take_out(tx, project_id: UUID, member_id: UUID) -> bool:
    """Mark a member removed, end their laptops' keys and their agents' sessions. False if already out."""
    gone = await tx.fetchval(
        "UPDATE members SET removed_at = now() WHERE id = $1 AND project_id = $2 AND removed_at IS NULL "
        "RETURNING id", member_id, project_id)
    if gone is None:
        return False
    await tx.execute("DELETE FROM devices WHERE member_id = $1", member_id)
    await tx.execute(
        """UPDATE claims SET released_at = now() WHERE released_at IS NULL
           AND session_id IN (SELECT id FROM sessions WHERE member_id = $1)""", member_id)
    await tx.execute("UPDATE sessions SET ended_at = now() WHERE member_id = $1 AND ended_at IS NULL", member_id)
    await tx.execute(  # their open requests for others' OK: nobody is left to cancel them
        """UPDATE restores SET status = 'cancelled', decided_at = now(),
                  status_reason = 'The person who asked is no longer in the project.'
           WHERE requested_by = $1 AND status = 'waiting'""", member_id)
    return True


async def people(db: Database, member: Member) -> People:
    async with db.connection() as conn:
        owner = await _owner_account(conn, member.project_id)
        you_own_it = await _is_owner(conn, member)
        rows = await conn.fetch(
            """SELECT m.id, m.name, m.joined_at, m.account_id, a.email
               FROM members m LEFT JOIN accounts a ON a.id = m.account_id
               WHERE m.project_id = $1 AND m.removed_at IS NULL ORDER BY m.joined_at, m.name""",
            member.project_id)
        laptops = await conn.fetch(
            """SELECT d.id, d.member_id, d.name, d.created_at, d.last_seen
               FROM devices d JOIN members m ON m.id = d.member_id
               WHERE m.project_id = $1 AND m.removed_at IS NULL ORDER BY d.created_at""", member.project_id)
    by_member: dict[UUID, list[Laptop]] = {}
    for d in laptops:
        mine = d["member_id"] == member.id
        if not (mine or you_own_it):
            continue  # a teammate's laptops are theirs and the owner's business
        by_member.setdefault(d["member_id"], []).append(Laptop(
            id=d["id"], name=d["name"], added=d["created_at"], last_seen=d["last_seen"],
            this_one=d["id"] == member.device_id))
    return People(you_own_it=you_own_it, people=[PersonInProject(
        member_id=r["id"], name=r["name"], joined=r["joined_at"],
        email=r["email"] if you_own_it else None,  # emails only for the owner, who let them in
        owner=owner is not None and r["account_id"] == owner, you=r["id"] == member.id,
        laptops=by_member.get(r["id"], [])) for r in rows])


async def remove(db: Database, member: Member, member_id: UUID) -> Done:
    async with db.transaction() as tx:
        await tx.execute("SELECT 1 FROM projects WHERE id = $1 FOR UPDATE", member.project_id)  # one at a time
        if not await _is_owner(tx, member):
            raise HTTPException(403, "Only the project's owner can remove people.")
        if member_id == member.id:
            raise HTTPException(409, "You own this project, so you can't remove yourself. Delete the project instead.")
        name = await tx.fetchval("SELECT name FROM members WHERE id = $1 AND project_id = $2 AND removed_at IS NULL",
                                 member_id, member.project_id)
        if name is None or not await _take_out(tx, member.project_id, member_id):
            raise HTTPException(404, "That person isn't in this project.")
    return Done(message=f"{name} was removed. Their laptops can't sync any more; their past work keeps their name.")


async def revoke(db: Database, member: Member, device_id: UUID) -> Done:
    async with db.transaction() as tx:
        owner = await _is_owner(tx, member)
        found = await tx.fetchrow(
            """SELECT d.member_id, d.name FROM devices d JOIN members m ON m.id = d.member_id
               WHERE d.id = $1 AND m.project_id = $2""", device_id, member.project_id)
        if found is None or not (owner or found["member_id"] == member.id):
            raise HTTPException(404, "There's no such laptop in this project.")  # others' laptops aren't yours
        await tx.execute("DELETE FROM devices WHERE id = $1", device_id)
    which = "This laptop" if device_id == member.device_id else (found["name"] or "That laptop")
    return Done(message=f"{which} can't sync this project any more. To use it again, join again.",
                member_id=found["member_id"])


async def leave(db: Database, member: Member) -> Done:
    async with db.transaction() as tx:
        if await _is_owner(tx, member):
            raise HTTPException(409, "You own this project, so you can't leave it. Delete the project instead.")
        await _take_out(tx, member.project_id, member.id)
    return Done(message="You left the project. Your files stay on your laptops; they just don't sync any more.")


async def delete_project(db: Database, member: Member, body: DeleteProject) -> Done:
    async with db.transaction() as tx:
        project = await tx.fetchrow("SELECT name, code FROM projects WHERE id = $1 FOR UPDATE", member.project_id)
        if not await _is_owner(tx, member):
            raise HTTPException(403, "Only the project's owner can delete it.")
        if body.code.strip().upper() != project["code"]:
            raise HTTPException(422, f"To delete it, type the project's code ({project['code']}) exactly.")
        # Everything in it goes too (every table's rows belong to the project and are deleted with it).
        await tx.execute("DELETE FROM projects WHERE id = $1", member.project_id)
    return Done(message=f"{project['name']} was deleted, with its history. Files on people's laptops stay there.")


# --- HTTP routes ---

@router.get("/projects/{project_id}/people")
async def people_route(project_id: UUID, request: Request, member: Member = Depends(project_member)) -> People:
    return await people(request.app.state.db, member)


@router.delete("/projects/{project_id}/people/{member_id}")
async def remove_route(project_id: UUID, member_id: UUID, request: Request,
                       member: Member = Depends(project_member)) -> Done:
    done = await remove(request.app.state.db, member, member_id)
    request.app.state.hub.shut_out(project_id, member_id)
    return done


@router.delete("/projects/{project_id}/laptops/{device_id}")
async def revoke_route(project_id: UUID, device_id: UUID, request: Request,
                       member: Member = Depends(project_member)) -> Done:
    done = await revoke(request.app.state.db, member, device_id)
    request.app.state.hub.shut_out(project_id, done.member_id)  # their other laptops reconnect at once
    return done


@router.post("/projects/{project_id}/leave")
async def leave_route(project_id: UUID, request: Request, member: Member = Depends(project_member)) -> Done:
    done = await leave(request.app.state.db, member)
    request.app.state.hub.shut_out(project_id, member.id)
    return done


@router.post("/projects/{project_id}/delete")
async def delete_route(project_id: UUID, body: DeleteProject, request: Request,
                       member: Member = Depends(project_member)) -> Done:
    done = await delete_project(request.app.state.db, member, body)
    request.app.state.hub.shut_out(project_id)
    return done
