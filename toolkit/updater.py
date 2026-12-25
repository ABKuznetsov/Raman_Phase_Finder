"""Native launchers and desktop adapters use a single update policy."""
from pathlib import Path


def update(sci: Path, *, install: bool) -> int:
    from vibrational_finder.component_updates import update_cli

    return update_cli(install=install)
