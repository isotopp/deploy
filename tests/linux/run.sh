#!/bin/sh
# Build the test image and run the `linux` tests in a throwaway container.
# Arguments go to pytest, for example: tests/linux/run.sh -k smoke
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)

# The upgrade test starts from the real deploy 1.0.5, taken from the history.
old_revision=5996a9a2ca65c9aaa920696be22bfd1d35e788b1
old=$(mktemp -d)
trap 'rm -rf "$old"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if ! git -C "$root" archive --output="$old/source.tar" "$old_revision" src/deploy; then
    echo "The tests need deploy 1.0.5 from the Git history. Use a full clone." >&2
    exit 1
fi
mkdir "$old/tree"
tar -xf "$old/source.tar" -C "$old/tree"

# Run the image by its ID. Another checkout may move the tag to its own image.
image=$(podman build --quiet --tag localhost/deploy-linux-tests \
    --file "$root/tests/linux/Containerfile" "$root")

# --init removes processes that outlive their parent, as systemd does on a real server.
# Otherwise `ps` still lists them.
# label=disable lets SELinux hosts mount the source without relabelling it.
podman run --rm --init --network none --security-opt label=disable \
    --volume "$root:/src:ro" --volume "$old/tree:/opt/deploy-1.0.5:ro" "$image" \
    python -m pytest -m linux -p no:cacheprovider "$@"
