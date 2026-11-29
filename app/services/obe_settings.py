# ============================================================
# OBE attainment settings: how Direct (exam marks) and Indirect (course-exit survey) attainment are combined.
# Stored as `attainment_settings: {direct_weight, indirect_weight}` on the institute, with an optional override on a
# programme. Nothing stored means 100 / 0, so an institute that never opens this screen keeps today's Direct-only numbers.
# ============================================================

from numbers import Real
from typing import Any, Dict, Optional

DEFAULT_WEIGHTS = {"direct_weight": 100.0, "indirect_weight": 0.0}
FIELD = "attainment_settings"


def _weight(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must be a number")
    if not 0 <= value <= 100:
        raise ValueError(f"{name} must be between 0 and 100")
    return float(value)


def validate_weights(direct: Any, indirect: Any) -> Dict[str, float]:
    weights = {"direct_weight": _weight(direct, "direct_weight"), "indirect_weight": _weight(indirect, "indirect_weight")}
    if abs(weights["direct_weight"] + weights["indirect_weight"] - 100) > 1e-6:
        raise ValueError("direct_weight and indirect_weight must add up to 100")
    return weights


def _stored(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, float]]:
    """The weights saved on a document, or None when absent or no longer valid (never trusted blindly)."""
    saved = (doc or {}).get(FIELD)
    if not isinstance(saved, dict):
        return None
    try:
        return validate_weights(saved.get("direct_weight"), saved.get("indirect_weight"))
    except ValueError:
        return None


def resolve_weights(institute: Optional[Dict[str, Any]], programme: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The weights in force: the programme's own, else the institute's, else 100 / 0."""
    for source, doc in (("programme", programme), ("institute", institute)):
        weights = _stored(doc)
        if weights:
            return {**weights, "source": source}
    return {**DEFAULT_WEIGHTS, "source": "default"}


def combine(direct: Optional[float], indirect: Optional[float], weights: Dict[str, float]) -> Optional[float]:
    """Direct and Indirect blended by the weights. A course with no Indirect result is 100% Direct, never Direct x 0.8."""
    if direct is None:
        return None
    if indirect is None:
        return direct
    return round((direct * weights["direct_weight"] + indirect * weights["indirect_weight"]) / 100, 2)
