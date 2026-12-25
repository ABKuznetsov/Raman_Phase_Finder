from __future__ import annotations

import argparse
from collections.abc import Sequence
import os
import sys

from vibrational_finder.apps.frontend_startup import (
    FRONTEND_ENV, QT_FRONTEND, available_frontends, choose_frontend, frontend_label,
    load_external_frontend, qt_available, read_frontend_preference,
    set_current_frontend, write_frontend_preference,
)
from vibrational_finder.metadata import APP_NAME


def main(argv: Sequence[str] | None = None) -> int:
    """Select the desktop shell before importing any GUI toolkit."""
    from vibrational_finder.core.app_paths import configure_runtime_paths
    configure_runtime_paths()
    parser = argparse.ArgumentParser(description=APP_NAME, allow_abbrev=False)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--frontend", help=f"Use an installed desktop interface once (or set {FRONTEND_ENV}).")
    choice.add_argument("--set-frontend", metavar="NAME", help="Save the desktop interface for future launches.")
    choice.add_argument("--choose-frontend", action="store_true", help="Choose again and save the desktop interface.")
    choice.add_argument("--list-frontends", action="store_true", help="List installed desktop interfaces and exit.")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("files", nargs="*", help="One .rpff or .scp project or Raman spectra to import")
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Intermixed parsing must not reinterpret literal file paths as options.
    separator = arguments.index("--") if "--" in arguments else len(arguments)
    args = parser.parse_intermixed_args(arguments[:separator])
    args.files.extend(arguments[separator + 1:])

    try:
        if args.list_frontends:
            for name in available_frontends():
                print(f"{name}\t{frontend_label(name)}")
            return 0
        if args.set_frontend is not None:
            write_frontend_preference(args.set_frontend)
            return 0

        name = args.frontend if args.frontend is not None else os.environ.get(FRONTEND_ENV, "").strip() or None
        if args.choose_frontend or name is None:
            choices = available_frontends()
            saved = read_frontend_preference()
            name = saved if not args.choose_frontend and saved in choices else None
            if args.choose_frontend or (not args.smoke_test and name is None and len(choices) > 1):
                shown, selected = choose_frontend(choices)
                if shown and selected is None:
                    return 0
                if selected is not None:
                    write_frontend_preference(selected)
                    name = selected
                elif args.choose_frontend:
                    parser.error("No chooser is available. Use --list-frontends and --set-frontend NAME.")
            if name is None:
                if not choices:
                    parser.error("No desktop interface is installed. Use the raman-finder command for headless operation.")
                name = choices[0]

        if not args.files and not args.smoke_test:
            from vibrational_finder.core.document_history import recover_document
            recovered = recover_document()
            if recovered:
                args.files.append(str(recovered))
        set_current_frontend(name)
        if "RAMAN_UI_LANGUAGE" not in os.environ:
            from vibrational_finder.interface_model.language import load_saved_language
            load_saved_language()
        if name == QT_FRONTEND:
            if not qt_available():
                parser.error("Qt is not installed. Install Raman Phase Finder with the 'qt' extra, "
                             "or use --list-frontends and --frontend NAME.")
            from vibrational_finder.apps.distribution import qt_renderer
            with qt_renderer():
                from vibrational_finder.apps.finder_gui_next import main as qt_main
                return qt_main([*(["--smoke-test"] if args.smoke_test else []), "--", *args.files])

        provider = load_external_frontend(name)
        from vibrational_finder.apps.frontend_session import FrontendSession
        from vibrational_finder.apps.startup_handshake import StartupHandshake

        handshake = StartupHandshake.from_environment()
        with FrontendSession(args.files, handshake) as host:
            handshake.mark_prepared()
            handshake.wait_until_show()
            if args.smoke_test and type(provider).__module__ == "vibrational_finder.tkinter_preview.desktop":
                status = provider.run(host, smoke_test=True)
            else:
                status = provider.run(host)
        if type(status) is not int:
            parser.error(f"Frontend {name!r} returned a non-integer exit status.")
        return status
    except ImportError as exc:
        parser.error(f"Could not load the selected frontend: {exc}")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
