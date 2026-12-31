"""
Warning / critical / recovery thresholds with hysteresis (pure functions).

A signal escalates as soon as a threshold is crossed but only de-escalates when it has fallen below the RECOVERY
threshold (threshold x ratio for "high is bad", threshold / ratio for "low is bad"). A value hovering around a limit
therefore cannot flip the level - and so the mitigations driven by it - back and forth.
"""

RANK = {"ok": 0, "warning": 1, "critical": 2}


def next_level(prev, value, warn, crit, ratio=0.8, low_is_bad=False):
    """prev in {None, "ok", "warning", "critical"} -> new level. For low_is_bad signals warn > crit (minimums)."""
    if value is None:
        return prev or "ok"
    if low_is_bad:
        level = "critical" if value <= crit else "warning" if value <= warn else "ok"
        crit_clear, warn_clear = crit / ratio, warn / ratio
        if prev == "critical" and level != "critical" and value < crit_clear:
            level = "critical"
        if level == "ok" and prev in ("warning", "critical") and value < warn_clear:
            level = "warning"
    else:
        level = "critical" if value >= crit else "warning" if value >= warn else "ok"
        crit_clear, warn_clear = crit * ratio, warn * ratio
        if prev == "critical" and level != "critical" and value > crit_clear:
            level = "critical"
        if level == "ok" and prev in ("warning", "critical") and value > warn_clear:
            level = "warning"
    return level
