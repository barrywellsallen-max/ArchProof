#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
for python in python3.12 python3; do
  if command -v "$python" >/dev/null 2>&1 && "$python" -c 'import sys; sys.exit(sys.version_info[:2] != (3,12))'; then
    exec "$python" scripts/update_source.py "$@"
  fi
done
echo '需要 Python 3.12：https://www.python.org/downloads/'
exit 1
