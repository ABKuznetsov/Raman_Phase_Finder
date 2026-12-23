from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def main() -> int:
    if sys.argv[1:2] == ["project"]:
        return project_main(sys.argv[2:])
    from vibrational_finder.core.models import SignalKind
    from vibrational_finder.apps.finder_cli import run_single_kind

    return run_single_kind(SignalKind.RAMAN)


def project_main(argv) -> int:
    from vibrational_finder.apps.project_workflow import run_project

    parser = argparse.ArgumentParser(prog="raman-finder project", description="Run a project without a GUI.")
    parser.add_argument("project", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New RPFF file for results")
    parser.add_argument("--map", type=int, dest="map_number", help="Use the mean spectrum of map 1, 2, ...")
    parser.add_argument("--pixels", help="Pixel X Y or rectangle X1 Y1 X2 Y2, zero based, inclusive")
    parser.add_argument("--workflow", type=Path, help="Single-spectrum recipe JSON. Default is intensity summary.")
    args = parser.parse_args(argv)
    try:
        report = run_project(**vars(args))
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
