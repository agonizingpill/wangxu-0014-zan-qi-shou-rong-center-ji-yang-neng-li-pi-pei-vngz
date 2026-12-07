"""Placement desk offers, confirmations, custody receipts and commitment resolution."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import custody, home_changes, offers

router = APIRouter(prefix="/placements", tags=["Placement desk"])


@router.get("")
def list_placements(
    animal: str | None = None,
    home: str | None = None,
    status: str | None = None,
    _actor=Depends(allow()),
):
    with transaction() as conn:
        return home_changes.list_placements(conn, animal=animal, home=home, status=status)


@router.post("", status_code=201)
def offer(body: offers.Offer, actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return offers.create(conn, body, actor["username"])


@router.post("/{placement}/reply")
def reply(placement: int, body: offers.Reply, _actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return offers.reply(conn, placement, body)


@router.post("/{placement}/resolve")
def resolve(
    placement: int,
    body: home_changes.ResolveBody,
    actor=Depends(allow("admin", "operator")),
):
    with transaction() as conn:
        return home_changes.resolve_commitment(
            conn, placement, body.decision, body.note, actor["username"]
        )


@router.post("/{placement}/keep", status_code=201)
def keep_commitment(
    placement: int,
    body: home_changes.CommitmentNote | None = None,
    actor=Depends(allow("admin", "operator")),
):
    note = body.note if body is not None else None
    with transaction() as conn:
        return home_changes.resolve_commitment(conn, placement, "keep", note, actor["username"])


@router.post("/{placement}/release", status_code=201)
def release_commitment(
    placement: int,
    body: home_changes.CommitmentNote | None = None,
    actor=Depends(allow("admin", "operator")),
):
    note = body.note if body is not None else None
    with transaction() as conn:
        return home_changes.resolve_commitment(conn, placement, "release", note, actor["username"])


@router.post("/{placement}/cancel", status_code=201)
def cancel_commitment(
    placement: int,
    body: home_changes.CommitmentNote | None = None,
    actor=Depends(allow("admin", "operator")),
):
    note = body.note if body is not None else None
    with transaction() as conn:
        return home_changes.resolve_commitment(conn, placement, "release", note, actor["username"])


@router.post("/{placement}/handoff", status_code=201)
def handoff(placement: int, body: custody.Handoff, _actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return custody.hand_over(conn, placement, body)


@router.post("/{placement}/return", status_code=201)
def returned(placement: int, body: custody.FosterReturn, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return custody.receive_back(conn, placement, body, actor["username"])


@router.get("/{placement}")
def timeline(placement: int, _actor=Depends(allow())):
    with transaction() as conn:
        return custody.timeline(conn, placement)
