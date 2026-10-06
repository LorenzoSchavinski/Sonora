def recent_changes_lines(changes: list[str], indent: str = "") -> list[str]:
    """Accepted "+ / -" profile lines under a header that makes them win over the older profile."""
    return [
        f"{indent}Recent confirmed changes (+ added line, - removed line), newer than the "
        "profile they summarize; where they conflict, these win:",
        *(f"{indent}  {line}" for line in changes),
    ]
