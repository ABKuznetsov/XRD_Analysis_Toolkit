#!/bin/sh
base=$(CDPATH= cd -- "$(dirname "$0")" && pwd) || exit 1
parent_env=""
if [ -f "$base/../.venv/pyvenv.cfg" ] && [ -f "$base/../pytest.ini" ]; then
    parent_env="$base/../.venv/bin/python"
fi
for py in "${SCI_PLATFORM_PYTHON:-}" "$base/.venv/bin/python" "$parent_env" python3.11 python3.12 python3.13 python3.14 python3.15 python3; do
    if [ -n "$py" ] && "$py" -B -c 'import sys; assert (3,11)<=sys.version_info[:2]<=(3,15)' >/dev/null 2>&1; then
        exec "$py" -B "$base/launch.py" "$@"
    fi
done
echo "Install Python 3.11–3.15 as described in README.md."
exit 1
