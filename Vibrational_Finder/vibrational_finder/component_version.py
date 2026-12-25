"""Version ordering shared with the bootstrap compatibility check."""
import re

VERSION = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?:(a|b|rc|\.post)(\d{1,6}))?", re.ASCII)


def version_key(value):
    match = VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Invalid version")
    a, b, c, tag, n = match.groups()
    return int(a), int(b), int(c), {"a": 0, "b": 1, "rc": 2, None: 3, ".post": 4}[tag], int(n or 0)
