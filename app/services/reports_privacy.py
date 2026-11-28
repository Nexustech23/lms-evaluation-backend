# ============================================================
# Reports: small-group rules and the stamp that goes on every report.
#
# A rate worked out from a few students says little and can point at a person. Every rate carries a display state:
#   normal      40 or more students: show the number
#   low_n       10 to 39 students: show the number with a "low number" flag
#   suppressed  under 10 students: the rate AND its counts are removed from what is sent (screen, Excel and PDF all
#               read the same payload, so nothing can leak through a tooltip, a table or a file)
#   no_data     no student at all, or no value could be worked out: shown as "-"
#   true_zero   a real 0 from 10 or more students: shown as 0
# Complementary suppression: when exactly one part of a whole is hidden and the whole is shown, the next-smallest part is
# hidden too, so the hidden part cannot be worked out by subtraction.
# The limits are our own policy (10 is the common norm for education statistics; 40 is our choice), not a legal rule.
# ============================================================

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

SMALL_GROUP = 10                         # under this many students: hidden
LOW_NUMBER = 40                          # under this many (and 10 or more): shown with a "low number" flag
WORKING_COPY = "Working copy. Not an issued evidence pack: the numbers can change if marks or results change."
RULES_VERSION = "reports-rules-2026-11"  # changes whenever a definition used by the reports changes


def group_state(n: Optional[int], value: Any = "x") -> str:
    """The display state of a rate worked out from n students. `value` is only used to spot a real zero."""
    if not n:
        return "no_data"
    if n < SMALL_GROUP:
        return "suppressed"
    if value == 0:
        return "true_zero"
    return "low_n" if n < LOW_NUMBER else "normal"


def hidden_indexes(sizes: Sequence[Optional[int]]) -> Set[int]:
    """Which parts of a whole to hide. Every part under SMALL_GROUP is hidden; if exactly one is, the smallest of the
    others is hidden as well so the first cannot be recovered by subtraction."""
    hidden = {i for i, n in enumerate(sizes) if n is not None and 0 < n < SMALL_GROUP}
    if len(hidden) == 1:
        visible = [(n, i) for i, n in enumerate(sizes) if i not in hidden and n]
        if visible:
            hidden.add(min(visible)[1])
    return hidden


def hide_fields(row: Dict[str, Any], fields: Iterable[str]) -> Dict[str, Any]:
    """Blank the named fields of a row and mark it suppressed. The old `small` flag stays True for older screens."""
    for name in fields:
        if name in row:
            row[name] = {} if isinstance(row[name], dict) else None
    row["state"] = "suppressed"
    row["small"] = True
    return row


def stamp(report: str, scope_text: str, as_of: Optional[str], institute_name: Optional[str],
          note: Optional[str] = None) -> Dict[str, Any]:
    """The block printed on every report: when the data is correct up to, when the file was made, and what it covers."""
    return {
        "report": report, "institute": institute_name or None, "scope": scope_text,
        "data_as_of": as_of, "report_created": datetime.now(timezone.utc).isoformat(),
        "run_ref": "R-" + uuid.uuid4().hex[:8].upper(), "rules_version": RULES_VERSION, "note": note,
        "status": WORKING_COPY, "issued": False,
    }
