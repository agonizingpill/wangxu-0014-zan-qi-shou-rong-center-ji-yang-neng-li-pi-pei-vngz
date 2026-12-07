"""Apply the intake requirements before consulting a statistical ranking."""
from core.errors import DomainError


def capability_reasons(animal, home):
    """Species, weight, quiet-period and isolation hard constraints."""
    reasons = []
    if not home["active"]:
        reasons.append("home inactive")
    if animal["species"] != home["species"]:
        reasons.append("different species")
    if animal["weight_kg"] > home["max_weight_kg"]:
        reasons.append("weight capacity insufficient")
    if animal["quiet_days"] > home["quiet_days"]:
        reasons.append("quiet period too short")
    if animal["needs_isolation"] and not home["isolation_room"]:
        reasons.append("isolation room required")
    return reasons


def capacity_reasons(home):
    if home["occupied"] >= home["capacity"]:
        return ["capacity exhausted"]
    return []


def incompatibilities(animal, home):
    reasons = capability_reasons(animal, home)
    reasons.extend(capacity_reasons(home))
    return reasons


def require_eligible(animal, home):
    reasons = incompatibilities(animal, home)
    if reasons:
        raise DomainError(409, ", ".join(reasons))
