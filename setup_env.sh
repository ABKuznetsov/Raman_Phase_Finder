#!/usr/bin/env bash
exec /bin/bash "$(dirname "$0")/toolkit/native_python.sh" --setup-only "$@"
