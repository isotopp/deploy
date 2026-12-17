#!/bin/sh
# Show the failure in a throwaway container without network: run.sh [experiment] [repeats]
# Experiments: quick (the default), sweep, methods, hint, names, unchanged, twice, lost, limit.
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
root=$(CDPATH='' cd -- "$here/../../.." && pwd)
image=$(podman build --quiet --tag localhost/deploy-double-restart "$here")
container=$(podman run --detach --systemd=always --network none --memory 450m \
    --hostname server.lab.test --security-opt label=disable \
    --volume "$root:/src:ro" --volume "$here/lab.py:/lab.py:ro" "$image")
trap 'podman rm --force --time 0 "$container" >/dev/null' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
sleep 4 # for systemd
podman exec "$container" python3 /lab.py setup
podman exec "$container" python3 /lab.py "${1:-quick}" "${2:-1}" | grep '^RESULT'
