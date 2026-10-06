def recent_changes_lines(changes: list[str], indent: str = "") -> list[str]:
    """Accepted "+ / -" profile lines, oldest first, under a header that makes them
    win over the older profile and the later line win over the earlier."""
    return [
        f"{indent}Recent confirmed changes (+ added line, - removed line), newer than the "
        "profile above; where they conflict with it, these win, and a later line beats an earlier one:",
        *(f"{indent}  {line}" for line in changes),
    ]
