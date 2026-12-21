#!/bin/zsh
exec /bin/bash "$(dirname "$0")/toolkit/native_python.sh" --setup-only "$@"
