#!/bin/zsh
exec /bin/zsh "$(dirname "$0")/run_finder.command" --update "$@"
