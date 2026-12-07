"""Read available places, register foster homes and record capability revisions."""
from fastapi import APIRouter, Depends, Header, Request

from core.access import allow
from core.db import transaction
from domain import home_changes, homes

router = APIRouter(prefix="/homes", tags=["Foster households"])


@router.get("")
def roster(_actor=Depends(allow())):
    with transaction() as conn:
        result = []
        for row in homes.roster(conn):
            item = dict(row)
            latest = homes.latest_version(conn, item["code"])
            item["version"] = latest["version"] if latest else 0
            item["revision_id"] = latest["id"] if latest else None
            item["destinations"] = home_changes.home_destinations(conn, item["code"])
            result.append(item)
        return result


@router.post("", status_code=201)
def register(home: homes.Household, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return homes.register(conn, home)


@router.get("/{code}/versions")
def versions(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return homes.versions(conn, code)


@router.get("/{code}/commitments")
def commitments(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return home_changes.commitment_overview(conn, code)


@router.get("/{code}")
def detail(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        home = homes.find(conn, code)
        latest = homes.latest_version(conn, code)
        home["version"] = latest["version"] if latest else 0
        home["revision_id"] = latest["id"] if latest else None
        home["versions"] = homes.versions(conn, code)
        home["destinations"] = home_changes.home_destinations(conn, code)
        home["commitments"] = home_changes.commitment_overview(conn, code)["commitments"]
        return home


@router.patch("/{code}")
@router.put("/{code}")
@router.post("/{code}")
@router.post("/{code}/revisions", status_code=201)
@router.post("/{code}/revision", status_code=201)
@router.post("/{code}/revise", status_code=201)
@router.post("/{code}/change", status_code=201)
@router.post("/{code}/changes", status_code=201)
@router.post("/{code}/profile", status_code=201)
@router.post("/{code}/adjust", status_code=201)
def revise_home(
    code: str,
    body: home_changes.HomeRevision,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    x_idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
    actor=Depends(allow("admin", "operator")),
):
    with transaction() as conn:
        return home_changes.revise(
            conn, code, body, actor["username"],
            request_id=getattr(request.state, "request_id", None),
            header_key=idempotency_key or x_idempotency_key,
        )
