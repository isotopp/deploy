#!/bin/sh
# Build the test image and run the `linux` tests in a throwaway container.
# Arguments go to pytest, for example: tests/linux/run.sh -k smoke
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
image=localhost/deploy-linux-tests

podman build --quiet --tag "$image" --file "$root/tests/linux/Containerfile" "$root"

# label=disable lets SELinux hosts mount the source without relabelling it.
exec podman run --rm --network none --security-opt label=disable \
    --volume "$root:/src:ro" "$image" \
    python -m pytest -m linux -p no:cacheprovider "$@"
