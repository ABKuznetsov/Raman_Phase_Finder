"""Export the stock Raman method catalog without starting Finder."""

import argparse
import json

from vibrational_finder.plugin_host.method_catalog import build_method_catalog
from vibrational_finder.plugin_host.scientific_executor import builtin_method_descriptors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--slot", help="Include only this exact method slot (e.g. analysis.gain).")
    args = parser.parse_args()
    methods = tuple(method for method in builtin_method_descriptors() if args.slot is None or method.slot == args.slot)
    try:
        text = json.dumps(build_method_catalog(methods), indent=2, allow_nan=False)
    except ValueError as exc:
        parser.error(str(exc))
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
