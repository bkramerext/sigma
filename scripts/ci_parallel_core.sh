#!/usr/bin/env bash
# Required CI uses the same offline boundary as the qualified pilot.
set -euo pipefail
test "$#" -eq 2
test "$(id -u)" -ne 0
: "${RUNNER_TEMP:?}" "${UV_CACHE_DIR:?}"
test -d "$UV_CACHE_DIR"
mode="$1"
unit="$2"
output="$RUNNER_TEMP/sigma-core-parallel-$mode-$unit"
test ! -e "$output"
home="$(mktemp -d "$RUNNER_TEMP/sigma-core-home.XXXXXX")"
trap 'rm -rf "$home"' EXIT
# Only the namespace setup uses root. Repository code runs as the runner UID.
sudo -n unshare --net --mount --propagation private /bin/bash -euc '
  /usr/sbin/ip link set lo up
  test "$(/usr/sbin/ip -o link show | wc -l)" -eq 1
  test -z "$(/usr/sbin/ip route show default)"
  /usr/bin/mount -t tmpfs -o mode=1777,size=1024m tmpfs /tmp
  exec /usr/bin/setpriv --reuid="$1" --regid="$2" --clear-groups --no-new-privs \
    /usr/bin/env -i PATH="$3" HOME="$4" CI=true SIGMA_CLOUD_AUTH_ENABLED=false \
    UV_OFFLINE=1 PIP_NO_INDEX=1 PYTHONUNBUFFERED=1 UV_CACHE_DIR="$5" \
    "$6/.venv/bin/python" "$6/tests/ci_parallel_production.py" "$7" "$8" "$9"
' bash "$(id -u)" "$(id -g)" "$PATH" "$home" "$UV_CACHE_DIR" "$PWD" "$mode" "$unit" "$output"
