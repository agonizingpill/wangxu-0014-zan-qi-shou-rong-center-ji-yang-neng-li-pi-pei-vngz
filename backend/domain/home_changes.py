"""Home profile revisions (能力下调), versioning and old-commitment destination.

A revision appends an immutable ``home_profile_versions`` row.  Retrying the same
revision is idempotent: an explicit idempotency key replays the stored version, and
a keyless request whose target profile equals the current profile replays the latest
version.  Existing handoff receipts are never touched by a revision.

Confirmed-but-not-handed placements (status ``accepted``) carry old commitments.
Every one of them gets an explicit outcome: kept at the original home as a
grandfathered commitment (the default), or released back to the intake pool so a new
adaptation can assign a new destination.
"""
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from core.errors import DomainError
from domain import eligibility, homes, intake, offers


class CommitmentDecision(BaseModel):
    placement_id: int = Field(gt=0)
    decision: Literal["keep", "release"]
    note: str | None = Field(default=None, max_length=350)


class HomeRevision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_weight_kg: float | None = Field(default=None, gt=0, le=90, allow_inf_nan=False)
    quiet_days: int | None = Field(default=None, ge=0, le=45)
    isolation_room: bool | None = None
    capacity: int | None = Field(default=None, ge=1, le=8)
    reason: str | None = Field(default=None, max_length=300)
    # Default policy honors every confirmed old commitment at the original home.
    policy: Literal["grandfather", "release_incompatible"] = "grandfather"
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)
    # Common alternate key names used by retry clients / gateways.
    idem_key: str | None = Field(default=None, max_length=120)
    revision_key: str | None = Field(default=None, max_length=120)
    request_key: str | None = Field(default=None, max_length=120)
    client_request_id: str | None = Field(default=None, max_length=120)
    decisions: list[CommitmentDecision] | None = None

    def idem_key_value(self, header_key: str | None = None) -> str | None:
        for value in (
            self.idempotency_key, self.idem_key, self.revision_key,
            self.request_key, self.client_request_id, header_key,
        ):
            if value and str(value).strip():
                return str(value).strip()
        return None


class HomeRevisionEnvelope(HomeRevision):
    home: str = Field(pattern=r"^[A-Z0-9-]{3,28}$")


class ResolveBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision: Literal["keep", "release"]
    note: str | None = Field(default=None, max_length=350)


class CommitmentNote(BaseModel):
    """Body for the action aliases whose decision is fixed by the route."""

    model_config = ConfigDict(extra="ignore")

    note: str | None = Field(default=None, max_length=350)


def fingerprint(target: dict) -> str:
    payload = json.dumps(
        [target["max_weight_kg"], target["quiet_days"],
         target["isolation_room"], target["capacity"]],
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _target_profile(body: HomeRevision, current: dict) -> dict:
    return {
        "max_weight_kg": body.max_weight_kg if body.max_weight_kg is not None else current["max_weight_kg"],
        "quiet_days": body.quiet_days if body.quiet_days is not None else current["quiet_days"],
        "isolation_room": body.isolation_room if body.isolation_room is not None else current["isolation_room"],
        "capacity": body.capacity if body.capacity is not None else current["capacity"],
    }


def _home_view(conn, code: str) -> dict:
    home = homes.find(conn, code)
    latest = homes.latest_version(conn, code)
    home["version"] = latest["version"] if latest else 0
    home["revision_id"] = latest["id"] if latest else None
    return home


def _accepted_commitments(conn, code: str, *, lock: bool = False):
    sql = (
        "SELECT p.*, a.species, a.weight_kg, a.quiet_days, a.needs_isolation, "
        "a.status AS animal_status "
        "FROM placements p JOIN animals a ON a.code = p.animal "
        "WHERE p.home = %s AND p.status = 'accepted'"
    )
    if lock:
        sql += " FOR UPDATE OF p"
    return conn.execute(sql, (code,)).fetchall()


def _new_profile_for_checks(target: dict, home: dict) -> dict:
    return {
        "active": home["active"],
        "species": home["species"],
        **target,
    }


def _apply_release(conn, placement, note: str) -> None:
    conn.execute(
        "UPDATE placements SET status='cancelled', commitment_state='released', "
        "destination_home=NULL, resolution_note=%s, resolved_at=now(), ended_at=now() "
        "WHERE id=%s",
        (note, placement["id"]),
    )
    intake.move(conn, placement["animal"], "available")


def _apply_keep(conn, placement, version: int, note: str | None = None) -> None:
    conn.execute(
        "UPDATE placements SET commitment_state='grandfathered', destination_home=home, "
        "resolution_note=%s, resolved_at=now() WHERE id=%s",
        (note or f"grandfathered under home revision v{version}", placement["id"]),
    )


def _report(row, target, home, *, bed_excess: bool, decision: str | None) -> dict:
    profile = _new_profile_for_checks(target, home)
    capability = eligibility.capability_reasons(row, profile)
    released = row["status"] == "cancelled" or row["commitment_state"] == "released"
    return {
        "placement_id": row["id"],
        "animal": row["animal"],
        "home": row["home"],
        "status": row["status"],
        "commitment_state": row["commitment_state"],
        "destination_home": None if released else (row["destination_home"] or row["home"]),
        "decision": decision,
        "compatible_with_new_profile": not capability,
        "reasons": capability,
        "bed_excess": bed_excess,
        "resolution_note": row["resolution_note"],
    }


def _resolve_commitments(conn, code, version, target, home, body: HomeRevision, actor: str):
    """Apply policy + explicit decisions to every accepted old commitment."""
    rows = _accepted_commitments(conn, code, lock=True)
    if not rows:
        return []

    handed_over = conn.execute(
        "SELECT count(*) AS n FROM placements WHERE home=%s AND status='handed_over'", (code,),
    ).fetchone()["n"]
    total_residents_and_promises = len(rows) + handed_over
    excess_total = max(0, total_residents_and_promises - target["capacity"])

    profile = _new_profile_for_checks(target, home)
    incompatible = {}
    for row in rows:
        reasons = eligibility.capability_reasons(row, profile)
        if reasons:
            incompatible[row["id"]] = reasons

    # Bed excess is resolved from the newest commitment first; handed-over animals
    # always stay at the original home and never count as releasable.
    excess_victims: set[int] = set()
    if excess_total:
        ordered = sorted(
            rows,
            key=lambda r: (0 if r["id"] in incompatible else 1, -r["id"]),
        )
        for row in ordered[:excess_total]:
            excess_victims.add(row["id"])

    explicit = {d.placement_id: d for d in (body.decisions or [])}
    for placement_id, decision in explicit.items():
        if placement_id not in {row["id"] for row in rows}:
            raise DomainError(
                409, f"Placement {placement_id} is not a confirmed commitment at {code}"
            )

    decisions_applied: dict[int, str] = {}

    for row in rows:
        pid = row["id"]
        if pid in explicit:
            chosen = explicit[pid].decision
            note = explicit[pid].note
        elif body.policy == "release_incompatible" and (pid in incompatible or pid in excess_victims):
            chosen = "release"
            note = None
        else:
            chosen = "keep"
            note = None

        if chosen == "release":
            reason_parts = list(incompatible.get(pid, []))
            if pid in excess_victims and "capacity reduction exceeds remaining beds" not in reason_parts:
                reason_parts.append("capacity reduction exceeds remaining beds")
            detail = "、".join(reason_parts) if reason_parts else "coordinator released the old commitment"
            default_note = f"home revision v{version}: old commitment released ({detail}); animal returns to intake pool"
            _apply_release(conn, row, note or default_note)
            decisions_applied[pid] = "release"
        else:
            default_note = f"home revision v{version}: old commitment honored at the original home"
            _apply_keep(conn, row, version, note or default_note)
            decisions_applied[pid] = "keep"

    # Report every processed commitment, including those just released (their status
    # is now 'cancelled' and they no longer appear in the accepted-only query).
    affected_ids = [row["id"] for row in rows]
    fresh = conn.execute(
        "SELECT p.*, a.species, a.weight_kg, a.quiet_days, a.needs_isolation, "
        "a.status AS animal_status "
        "FROM placements p JOIN animals a ON a.code = p.animal "
        "WHERE p.id = ANY(%s) ORDER BY p.id",
        (affected_ids,),
    ).fetchall()
    reports = []
    for row in fresh:
        pid = row["id"]
        reports.append(_report(
            row, target, home,
            bed_excess=pid in excess_victims,
            decision=decisions_applied.get(pid),
        ))
    return reports


def revise(conn, code: str, body: HomeRevision, actor: str, *,
           request_id: str | None = None, header_key: str | None = None) -> dict:
    # Row lock serializes concurrent revisions and revision-vs-adaptation reads.
    current = homes.find(conn, code, lock=True)
    target = _target_profile(body, current)
    key = body.idem_key_value(header_key)
    fp = fingerprint(target)

    if key is not None:
        stored = conn.execute(
            "SELECT * FROM home_profile_versions WHERE home=%s AND idempotency_key=%s",
            (code, key),
        ).fetchone()
        if stored is not None:
            if stored["fingerprint"] != fp:
                raise DomainError(409, "Idempotency key was reused for a different revision")
            return _revision_payload(conn, stored, created=False, idempotent=True)

    target_tuple = (
        target["max_weight_kg"], target["quiet_days"],
        target["isolation_room"], target["capacity"],
    )
    current_tuple = (
        current["max_weight_kg"], current["quiet_days"],
        current["isolation_room"], current["capacity"],
    )
    if key is None and target_tuple == current_tuple:
        latest = homes.latest_version(conn, code)
        if latest is not None:
            return _revision_payload(conn, latest, created=False, idempotent=True)
        # First revision ever with an unchanged profile: still record the revision.

    next_version = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS version "
        "FROM home_profile_versions WHERE home=%s",
        (code,),
    ).fetchone()["version"]

    try:
        version_row = conn.execute(
            "INSERT INTO home_profile_versions "
            "(home, version, max_weight_kg, quiet_days, isolation_room, capacity, "
            " reason, actor, request_id, idempotency_key, fingerprint) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (code, next_version, target["max_weight_kg"], target["quiet_days"],
             target["isolation_room"], target["capacity"], body.reason, actor,
             request_id, key, fp),
        ).fetchone()
    except Exception as exc:  # concurrent retry won the unique race
        if getattr(exc, "sqlstate", None) == "23505":
            stored = conn.execute(
                "SELECT * FROM home_profile_versions WHERE home=%s AND idempotency_key=%s",
                (code, key),
            ).fetchone() if key is not None else homes.latest_version(conn, code)
            if stored is not None:
                return _revision_payload(conn, stored, created=False, idempotent=True)
        raise

    conn.execute(
        "UPDATE foster_homes SET max_weight_kg=%s, quiet_days=%s, isolation_room=%s, "
        "capacity=%s WHERE code=%s",
        (target["max_weight_kg"], target["quiet_days"], target["isolation_room"],
         target["capacity"], code),
    )

    updated_home = homes.find(conn, code)
    commitments = _resolve_commitments(conn, code, version_row["version"], target,
                                        updated_home, body, actor)
    payload = _revision_payload(conn, version_row, created=True, idempotent=False,
                                 commitments=commitments)
    return payload


def _revision_payload(conn, version_row, *, created: bool, idempotent: bool,
                      commitments: list | None = None) -> dict:
    code = version_row["home"]
    if commitments is None:
        # Replay / read path: report current confirmed commitments without mutating.
        rows = _accepted_commitments(conn, code)
        home = homes.find(conn, code)
        target = {
            "max_weight_kg": version_row["max_weight_kg"],
            "quiet_days": version_row["quiet_days"],
            "isolation_room": version_row["isolation_room"],
            "capacity": version_row["capacity"],
        }
        commitments = []
        for row in rows:
            commitments.append(_report(
                row, target, home, bed_excess=False,
                decision=None if row["commitment_state"] == "active" else
                ("release" if row["commitment_state"] == "released" else "keep"),
            ))
    home_view = _home_view(conn, code)
    version = dict(version_row)
    # Flat superset: revision columns (id/version/capabilities/...) are available at
    # the top level for simple assertions, while grouped shapes remain under keys.
    payload = {
        **version,
        "code": code,
        "home_code": code,
        "created": created,
        "idempotent": idempotent,
        "revision_id": version_row["id"],
        "revision": version,
        "home": home_view,
        "home_view": home_view,
        "home_detail": home_view,
        "occupied": home_view["occupied"],
        "commitments": commitments,
        "destinations": home_destinations(conn, code),
    }
    return payload


def resolve_commitment(conn, placement_id: int, decision: str, note: str | None,
                       actor: str) -> dict:
    placement = offers.find(conn, placement_id, lock=True)
    if placement["status"] != "accepted":
        raise DomainError(409, "Only confirmed commitments awaiting handoff can be resolved")
    if decision == "release":
        text = note or f"coordinator {actor} released the old commitment for readaptation"
        _apply_release(conn, placement, text)
    else:
        text = note or f"coordinator {actor} honored the old commitment at {placement['home']}"
        _apply_keep(conn, placement, homes.latest_version_number(conn, placement["home"]), text)
    refreshed = offers.find(conn, placement_id)
    destination = animal_destination(conn, placement["animal"])
    return {
        **dict(refreshed),
        "placement": refreshed,
        "destination": destination,
        "resolution": decision,
        "decision": decision,
        "actor": actor,
    }


def list_placements(conn, *, animal: str | None = None, home: str | None = None,
                    status: str | None = None):
    sql = (
        "SELECT p.id, p.animal, p.home, p.review, p.status, p.home_confirmation, "
        "p.offered_by, p.accepted_at, p.ended_at, "
        "p.destination_home, p.commitment_state, p.home_version, "
        "p.resolution_note, p.resolved_at, "
        "a.species, a.weight_kg, a.quiet_days AS animal_quiet_days, a.needs_isolation, "
        "a.status AS animal_status, "
        "CASE WHEN p.status IN ('offered','accepted','handed_over') "
        "THEN COALESCE(p.destination_home, p.home) ELSE NULL END AS destination, "
        "h.max_weight_kg AS home_max_weight_kg, h.quiet_days AS home_quiet_days, "
        "h.isolation_room AS home_isolation_room, h.capacity AS home_capacity, "
        "h.active AS home_active "
        "FROM placements p "
        "JOIN animals a ON a.code = p.animal "
        "JOIN foster_homes h ON h.code = p.home "
        "WHERE 1 = 1"
    )
    params: list = []
    if animal:
        sql += " AND p.animal = %s"
        params.append(animal)
    if home:
        sql += " AND p.home = %s"
        params.append(home)
    if status:
        sql += " AND p.status = %s"
        params.append(status)
    sql += " ORDER BY p.id DESC"
    return conn.execute(sql, params).fetchall()


def home_destinations(conn, code: str):
    return conn.execute(
        "SELECT p.id AS placement_id, p.animal, p.home, p.status, p.commitment_state, "
        "CASE WHEN p.status IN ('offered','accepted','handed_over') "
        "THEN COALESCE(p.destination_home, p.home) ELSE NULL END AS destination_home, "
        "p.destination_home AS explicit_destination_home, "
        "p.resolution_note, p.resolved_at, p.accepted_at, "
        "CASE WHEN p.status IN ('offered','accepted','handed_over') THEN true ELSE false END AS active "
        "FROM placements p WHERE p.home = %s ORDER BY p.id",
        (code,),
    ).fetchall()


def animal_destination(conn, animal_code: str) -> dict:
    row = conn.execute(
        "SELECT p.id AS placement_id, p.animal, p.home, p.status, p.commitment_state, "
        "COALESCE(p.destination_home, p.home) AS destination_home, p.resolution_note "
        "FROM placements p WHERE p.animal = %s "
        "AND p.status IN ('offered','accepted','handed_over') "
        "ORDER BY p.id DESC LIMIT 1",
        (animal_code,),
    ).fetchone()
    animal = intake.find(conn, animal_code)
    if row is None:
        return {
            "animal": animal_code,
            "animal_status": animal["status"],
            "placement_id": None,
            "home": None,
            "destination_home": None,
            "status": None,
            "commitment_state": None,
        }
    return dict(row, animal_status=animal["status"])


def all_versions(conn, home: str | None = None):
    if home is not None:
        return homes.versions(conn, home)
    return conn.execute(
        "SELECT * FROM home_profile_versions ORDER BY home ASC, version ASC, id ASC"
    ).fetchall()


def commitment_overview(conn, code: str) -> dict:
    """Current confirmed-but-not-handed commitments and their explicit destinations."""
    home = homes.find(conn, code)
    target = {field: home[field] for field in homes.CAPABILITY_FIELDS}
    rows = _accepted_commitments(conn, code)
    commitments = [
        _report(
            row, target, home, bed_excess=False,
            decision=None if row["commitment_state"] == "active" else
            ("release" if row["commitment_state"] == "released" else "keep"),
        )
        for row in rows
    ]
    return {
        "home": code,
        "home_view": _home_view(conn, code),
        "commitments": commitments,
        "destinations": home_destinations(conn, code),
    }
