#!/usr/bin/env bash
# No Python is running yet. Print only the verified seed path to stdout.
set -eu
umask 077
pool="$1/apps/Raman Phase Finder/python"
target="$2"
digest=""
while read -r name sha source; do
    if [ "$name" = "$target" ]; then digest="$sha"; url="$source"; break; fi
done < "$(dirname "$0")/python-seeds.txt"
if ! [[ "$digest" =~ ^[0-9a-f]{64}$ ]]; then
    echo "No pinned Raman Python for $target" >&2
    exit 1
fi
root="$pool/$digest"
probe='import sys, venv, ensurepip, ssl, tkinter; tkinter.Tcl().eval("info patchlevel"); assert sys.version_info[:2] == ((3,12) if sys.platform=="darwin" else (3,14))'
if [ -d "$root" ]; then
    if ! "$root/bin/python3" -IB -c "$probe"; then
        echo "Damaged Python. Move $root aside and launch Raman again." >&2
        exit 1
    fi
    printf '%s\n' "$root/bin/python3"
    exit 0
fi
archive="${RAMAN_PYTHON_ARCHIVE:-}"
if [ -z "$archive" ]; then
    case "$(printf %s "${IR_RAMAN_OFFLINE:-}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
        1|true|on|yes) echo 'Offline: supply RAMAN_PYTHON_ARCHIVE.' >&2; exit 1 ;;
    esac
fi
mkdir -p "$pool"
stage="$(mktemp -d "$pool/.prepare.XXXXXXXX")"
trap 'rm -rf -- "$stage"' EXIT
if [ -z "$archive" ]; then
    archive="$stage/seed.tar.gz"
    echo "Downloading private Python for $target..." >&2
    curl -q --proto '=https' --proto-redir '=https' -fLsS --max-time 300 --retry 2 -o "$archive" "$url"
else
    cp "$archive" "$stage/seed.tar.gz"
    archive="$stage/seed.tar.gz"
fi
if command -v sha256sum >/dev/null; then
    actual="$(sha256sum < "$archive")"
else
    actual="$(shasum -a 256 < "$archive")"
fi
if [ "${actual%% *}" != "$digest" ]; then echo 'Python SHA-256 mismatch.' >&2; exit 1; fi
tar -xzf "$archive" -C "$stage"
"$stage/python/bin/python3" -IB -c "$probe"
# Both paths are on one filesystem. A concurrent winner is safe to reuse.
"$stage/python/bin/python3" -IB -c '
import os, sys
try:
    os.rename(sys.argv[1], sys.argv[2])
except OSError:
    if not os.path.isfile(os.path.join(sys.argv[2], "bin", "python3")):
        raise
' "$stage/python" "$root"
printf '%s\n' "$root/bin/python3"
