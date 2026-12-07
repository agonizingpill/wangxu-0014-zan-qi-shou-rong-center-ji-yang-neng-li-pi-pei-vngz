"""Persist immutable matching reviews and the exclusion rationale."""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain import eligibility, history, homes, intake, ranker


def evaluate(conn, animal_code):
    animal = intake.find(conn, animal_code, lock=True)
    if animal["status"] != "available":
        raise DomainError(409, "Matching requires an available intake")
    # Take home row locks before reading capabilities so a revision submitted at the
    # same time as this adaptation either commits first (and is fully visible here)
    # or waits for this review transaction; stale capabilities can never be used.
    conn.execute("SELECT code FROM foster_homes ORDER BY code FOR UPDATE")
    version_rows = conn.execute(
        "SELECT h.code AS home, COALESCE(MAX(v.version), 0) AS version "
        "FROM foster_homes h LEFT JOIN home_profile_versions v ON v.home = h.code "
        "GROUP BY h.code"
    ).fetchall()
    version_by_home = {row["home"]: row["version"] for row in version_rows}
    candidates, excluded = [], []
    for home in homes.roster(conn):
        reasons = eligibility.incompatibilities(animal, home)
        profile_version = version_by_home.get(home["code"], 0)
        if reasons:
            excluded.append({
                "home": home["code"], "reasons": reasons,
                "profile_version": profile_version,
            })
        else:
            candidate = dict(home)
            candidate["profile_version"] = profile_version
            candidates.append(candidate)
    examples = history.training(conn, animal["species"])
    ranked, depth = ranker.rank(animal, candidates, examples)
    for row in ranked:
        row["profile_version"] = version_by_home.get(row["home"], 0)
    return conn.execute(
        "INSERT INTO match_reviews(animal,recommendations,training_rows,model_depth) "
        "VALUES (%s,%s,%s,%s) RETURNING id,animal,recommendations,training_rows,model_depth",
        (animal_code, Jsonb({"ranked": ranked, "excluded": excluded}), len(examples), depth),
    ).fetchone()


def find(conn, review_id):
    review = conn.execute("SELECT * FROM match_reviews WHERE id=%s", (review_id,)).fetchone()
    if review is None:
        raise DomainError(404, "Matching review not found")
    return review


def require_recommendation(conn, review_id, animal, home):
    review = find(conn, review_id)
    if review["animal"] != animal or not any(
        row["home"] == home for row in review["recommendations"]["ranked"]
    ):
        raise DomainError(409, "Household is absent from this intake review")
