import re

_TAG = re.compile(r"</?[A-Za-z_][A-Za-z0-9_-]*>")


def defuse(text: str) -> str:
    """Strips tags from listener text so it cannot forge a prompt's delimited blocks."""
    return _TAG.sub("", text)
