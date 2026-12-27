from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def main() -> int:
    from vibrational_finder.core.app_paths import configure_runtime_paths
    configure_runtime_paths()
    from vibrational_finder.plugins.loading import loading_title, load_observer

    def report(event):
        if event.status == "loading" or event.error:
            message = event.error or loading_title()
            print(f"{message} · {event.line}", file=sys.stderr, flush=True)

    token = load_observer.set(report)
    try:
        return _run()
    finally:
        load_observer.reset(token)


def _run() -> int:
    if sys.argv[1:2] == ["permissions"]:
        from vibrational_finder.apps.plugin_access import permission_report
        argparse.ArgumentParser(prog="raman-finder permissions").parse_args(sys.argv[2:])
        print(json.dumps(permission_report(), ensure_ascii=False))
        return 0
    if sys.argv[1:2] == ["verify-summary"]:
        from vibrational_finder.apps.project_workflow import verify_summary
        parser = argparse.ArgumentParser(prog="raman-finder verify-summary")
        parser.add_argument("project", type=Path)
        parser.add_argument("output_id")
        args = parser.parse_args(sys.argv[2:])
        try:
            print(json.dumps(verify_summary(args.project, args.output_id)))
        except (OSError, ValueError, ImportError) as exc:
            parser.error(str(exc))
        return 0
    if sys.argv[1:2] == ["update"]:
        from vibrational_finder.component_updates import update_cli
        parser = argparse.ArgumentParser(prog="raman-finder update")
        parser.add_argument("--install", action="store_true")
        parser.add_argument("--component", choices=("shell", "core"), default="shell")
        choice = parser.add_mutually_exclusive_group()
        choice.add_argument("--keep-previous", dest="keep", action="store_true", default=None)
        choice.add_argument("--download-on-rollback", dest="keep", action="store_false")
        args = parser.parse_args(sys.argv[2:])
        try:
            return update_cli(install=args.install, keep_previous=args.keep, part=args.component)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(str(exc))
    if sys.argv[1:2] == ["commands"]:
        from vibrational_finder.apps.command_cli import main as commands_main
        return commands_main(sys.argv[2:])
    if sys.argv[1:2] == ["sdk"]:
        from vibrational_finder.plugin_host.scientific_sdk import developer_manifest
        parser = argparse.ArgumentParser(prog="raman-finder sdk")
        parser.add_argument("--output", type=Path)
        args = parser.parse_args(sys.argv[2:])
        text = json.dumps(developer_manifest(), ensure_ascii=False, indent=2, allow_nan=False)
        if args.output is None:
            print(text)
        else:
            try:
                with args.output.open("x", encoding="utf-8") as target:
                    print(text, file=target)
            except OSError as exc:
                parser.error(str(exc))
        return 0
    if sys.argv[1:2] == ["trace"]:
        from vibrational_finder.plugin_host.scientific_sdk import inspect_cell
        parser = argparse.ArgumentParser(prog="raman-finder trace")
        parser.add_argument("project", type=Path)
        parser.add_argument("index", nargs="+", type=int, help="Zero-based array indices, channel last")
        parser.add_argument("--map", type=int, help="Map number in a Raman SCP project, starting at 1")
        args = parser.parse_args(sys.argv[2:])
        name = "signal"
        try:
            if args.map is not None:
                from vibrational_finder.io import load_project
                maps = load_project(args.project, lazy=True).maps
                if not 1 <= args.map <= len(maps):
                    raise ValueError("Choose an existing map.")
                name = "cube-" + maps[args.map-1].data.revision
            report = inspect_cell(args.project, tuple(args.index), name=name)
        except (OSError, ValueError, PermissionError) as exc:
            parser.error(str(exc))
        print(json.dumps(report, allow_nan=False))
        return 0
    if sys.argv[1:2] == ["series"]:
        from vibrational_finder.io import load_project
        from vibrational_finder.services.core_intensity_summary import summarize_series

        parser = argparse.ArgumentParser(prog="raman-finder series")
        parser.add_argument("project", type=Path)
        parser.add_argument("--work", required=True, type=Path, help="Private local directory for resuming this series")
        parser.add_argument("--max-steps", type=int)
        args = parser.parse_args(sys.argv[2:])
        try:
            report = summarize_series(load_project(args.project), args.work, max_steps=args.max_steps)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print(json.dumps(report, allow_nan=False))
        return 0
    if sys.argv[1:2] == ["volume"]:
        from vibrational_finder.apps.raman_volume_cli import main as volume_main
        return volume_main(sys.argv[2:])
    if sys.argv[1:2] == ["project"]:
        return project_main(sys.argv[2:])
    from vibrational_finder.core.models import SignalKind
    from vibrational_finder.apps.finder_cli import run_single_kind

    return run_single_kind(SignalKind.RAMAN)


def project_main(argv) -> int:
    from vibrational_finder.apps.project_workflow import run_project

    parser = argparse.ArgumentParser(prog="raman-finder project", description="Run a project without a GUI.")
    parser.add_argument("project", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New RPFF or SCP file for results")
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
