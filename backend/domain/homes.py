"""Foster household capabilities and transactional capacity accounting."""
from core.errors import DomainError
from domain.intake import Species
from pydantic import BaseModel, Field


class Household(BaseModel):
    code: str = Field(pattern=r"^[A-Z0-9-]{3,28}$")
    species: Species
    max_weight_kg: float = Field(gt=0, le=90, allow_inf_nan=False)
    quiet_days: int = Field(ge=0, le=45)
    isolation_room: bool
    capacity: int = Field(ge=1, le=8)


CAPABILITY_FIELDS = ("max_weight_kg", "quiet_days", "isolation_room", "capacity")


def register(conn, home):
    return conn.execute(
        "INSERT INTO foster_homes(code,species,max_weight_kg,quiet_days,isolation_room,capacity) "
        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
        (home.code, home.species, home.max_weight_kg, home.quiet_days,
         home.isolation_room, home.capacity),
    ).fetchone()


def occupied(conn, code):
    return conn.execute(
        "SELECT count(*) AS n FROM placements WHERE home=%s AND status IN ('accepted','handed_over')",
        (code,),
    ).fetchone()["n"]


def find(conn, code, *, lock=False):
    sql = "SELECT * FROM foster_homes WHERE code=%s"
    home = conn.execute(sql + (" FOR UPDATE" if lock else ""), (code,)).fetchone()
    if home is None:
        raise DomainError(404, "Foster household not found")
    return dict(home, occupied=occupied(conn, code))


def roster(conn):
    return conn.execute(
        "SELECT h.*, count(p.id) AS occupied FROM foster_homes h "
        "LEFT JOIN placements p ON p.home=h.code AND p.status IN ('accepted','handed_over') "
        "GROUP BY h.code ORDER BY h.code"
    ).fetchall()


def versions(conn, code):
    if conn.execute("SELECT 1 FROM foster_homes WHERE code=%s", (code,)).fetchone() is None:
        raise DomainError(404, "Foster household not found")
    return conn.execute(
        "SELECT * FROM home_profile_versions WHERE home=%s ORDER BY version ASC, id ASC",
        (code,),
    ).fetchall()


def latest_version(conn, code):
    return conn.execute(
        "SELECT * FROM home_profile_versions WHERE home=%s ORDER BY version DESC, id DESC LIMIT 1",
        (code,),
    ).fetchone()


def latest_version_number(conn, code):
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) AS version FROM home_profile_versions WHERE home=%s",
        (code,),
    ).fetchone()
    return row["version"]
