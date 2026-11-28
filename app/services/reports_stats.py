# ============================================================
# Reports: the small piece of statistics the scorecard needs, in plain Python (no library).
#
# "Could this change just be luck?" For two pass rates we use the Newcombe (method 10) 95% interval for the difference of two
# proportions, built from Wilson intervals. It behaves well for small groups and for rates near 0 % and 100 %, where the
# textbook formula collapses to zero width. A change is called clear only when the interval excludes 0.
# ============================================================

import math
from typing import Optional, Tuple

Z = 1.959964                              # 95 %


def wilson(successes: int, n: int, z: float = Z) -> Tuple[float, float]:
    """The Wilson score interval for a proportion, as fractions between 0 and 1."""
    if n <= 0:
        return (0.0, 1.0)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def newcombe_difference(s1: int, n1: int, s2: int, n2: int) -> Optional[Tuple[float, float, float]]:
    """(difference, lower, upper) of p1 - p2 in percentage points, or None when either group is empty."""
    if n1 <= 0 or n2 <= 0:
        return None
    p1, p2 = s1 / n1, s2 / n2
    l1, u1 = wilson(s1, n1)
    l2, u2 = wilson(s2, n2)
    d = p1 - p2
    lower = d - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)
    upper = d + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)
    return (round(d * 100, 1), round(lower * 100, 1), round(upper * 100, 1))
