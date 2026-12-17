#!/bin/sh
# Start the demo server. It has no network: the certificate authority runs inside.
set -eu
demo=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
root=$(git -C "$demo" rev-parse --show-toplevel)
podman build --quiet --tag localhost/deploy-linux-tests \
    --file "$root/tests/linux/Containerfile" "$root"
podman build --quiet --tag localhost/deploy-demo "$demo"
podman run --detach --name deploy-demo --hostname server.example.net --network none \
    --privileged --systemd=always --volume "$root:/src:ro" localhost/deploy-demo
# Version 1.1.0, from which the demo upgrades.
git -C "$root" archive a54669e src/deploy pyproject.toml |
    podman exec --interactive deploy-demo sh -c 'mkdir /opt/old && tar -x -C /opt/old'
podman exec deploy-demo sh /src/developer/2026-12-17-security-review/demo/setup.sh
