#!/usr/bin/env bash
# The only job of the Unix wrapper is to start a compatible Python.
set -e

toolkit_root="$(cd "$(dirname "$0")" && pwd)"
app_root="$(dirname "$toolkit_root")"
platform="$(/usr/bin/uname -s)"
native=()
if [ "$platform" = Darwin ]; then
    sci_root="${IR_RAMAN_SCI_ROOT:-${SCI_MANAGER_ROOT:-$HOME/Library/Application Support/Sci}}"
    # The installed command and Finder must use the same offline launcher.
    launcher="$app_root/../../MacOS/ir-raman-phase-finder"
    if [ -f "$toolkit_root/python-target.txt" ] && [ -x "$launcher" ]; then
        exec "$launcher" "$@"
    fi
    if [ "$(/usr/sbin/sysctl -in hw.optional.arm64 2>/dev/null || true)" = 1 ]; then
        native=(/usr/bin/arch -arm64)
    fi
else
    sci_root="${IR_RAMAN_SCI_ROOT:-$HOME/.local/share/Sci}"
fi

fallback=""
native_sci=""
if [ "$platform" = Darwin ]; then
    native_sci="$sci_root/env-x86_64/bin/python"
    if [ "${#native[@]}" -ne 0 ]; then native_sci="$sci_root/env-arm64/bin/python"; fi
fi
for candidate in \
    "${RAMAN_BOOTSTRAP_PYTHON:-}" "$sci_root/env/bin/python" "$native_sci" \
    "$sci_root"/env3[0-9][0-9]/bin/python "$sci_root/python/bin/python3" \
    "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3" \
    "/opt/homebrew/bin/python3.14" "$(command -v python3.14 || true)" \
    "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3" \
    "/opt/homebrew/bin/python3.13" "$(command -v python3.13 || true)" \
    "/Library/Frameworks/Python.framework/Versions/3.15/bin/python3" \
    "/opt/homebrew/bin/python3.15" "$(command -v python3.15 || true)" \
    "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3" \
    "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3" \
    "/opt/homebrew/bin/python3.12" "/opt/homebrew/bin/python3.11" \
    "$(command -v python3.12 || true)" "$(command -v python3.11 || true)" \
    "/usr/local/bin/python3" "/usr/bin/python3" "$(command -v python3 || true)"
do
    [ -x "$candidate" ] || continue
    [ ! -f "${candidate%/bin/*}/.installing" ] || continue
    status=0
    "${native[@]}" "$candidate" -IB "$toolkit_root/seed_probe.py" >/dev/null 2>&1 || status=$?
    if [ "$status" -eq 0 ]; then
        exec "${native[@]}" "$candidate" -B "$toolkit_root/raman_bootstrap.py" "$@"
    fi
    if [ "$status" -eq 3 ] && [ -z "$fallback" ]; then
        fallback="$candidate"
    fi
done
if [ -n "$fallback" ] && [ ! -f "$toolkit_root/python-target.txt" ]; then
    # A version-compatible Python can still start an already prepared runtime.
    exec "${native[@]}" "$fallback" -B "$toolkit_root/raman_bootstrap.py" "$@"
fi

if [ -f "$toolkit_root/acquire_python.sh" ]; then
    cpu="$(/usr/bin/uname -m)"
    if [ "$cpu" = arm64 ] || [ "${#native[@]}" -ne 0 ]; then cpu=aarch64; fi
    case "$platform" in
        Darwin) target="$cpu-apple-darwin" ;;
        Linux) target="$cpu-unknown-linux-gnu" ;;
        *) target=unsupported ;;
    esac
    if [ -f "$toolkit_root/python-target.txt" ]; then
        export RAMAN_PYTHON_ARCHIVE="$toolkit_root/python.tar.gz"
    fi
    if seed="$(/bin/bash "$toolkit_root/acquire_python.sh" "$sci_root" "$target")"; then
        exec "${native[@]}" "$seed" -B "$toolkit_root/raman_bootstrap.py" "$@"
    fi
fi

message='Raman Phase Finder needs 64-bit Python 3.11 through 3.15 with the GIL. To use Tkinter, use a Python build with Tcl/Tk support, then reopen Raman.'
printf '%s\n' "$message" >&2
if [[ "$platform" = Darwin && $# -eq 0 && ! -t 0 && ! -t 1 && ! -t 2 && -z "${CI:-}" && -z "${SSH_CONNECTION:-}" ]]; then
    /usr/bin/osascript -e 'on run argv
        display dialog (item 1 of argv) with title "Raman Phase Finder" buttons {"OK"} default button "OK" with icon stop
    end run' "$message" </dev/null >/dev/null 2>&1 || true
fi
exit 1
