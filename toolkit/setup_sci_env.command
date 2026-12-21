#!/bin/zsh
if [[ -n "${RAMAN_SETUP_PYTHON:-}" ]]; then
    export RAMAN_BOOTSTRAP_PYTHON="$RAMAN_SETUP_PYTHON"
fi
case "${RAMAN_SETUP_FRONTEND:-}" in
    "") exec /bin/bash "$(dirname "$0")/native_python.sh" --setup-only "$@" ;;
    core) exec /bin/bash "$(dirname "$0")/native_python.sh" --setup-only --core-only "$@" ;;
    *) exec /bin/bash "$(dirname "$0")/native_python.sh" --setup-only --frontend "$RAMAN_SETUP_FRONTEND" "$@" ;;
esac
