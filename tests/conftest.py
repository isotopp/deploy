from __future__ import annotations

import os
from pathlib import Path

import pytest

LINUX_TESTS = Path(__file__).parent / "linux"
# Only tests/linux/Containerfile creates this file. Being root is not enough: these
# tests create users and rewrite /etc, which would damage an administrator's server.
IMAGE_MARKER = Path("/etc/deploy-linux-tests")
# Podman creates this file in every container it starts.
CONTAINER_MARKER = Path("/run/.containerenv")


def _outside_container_reason() -> str | None:
    if IMAGE_MARKER.is_file() and CONTAINER_MARKER.exists() and os.geteuid() == 0:
        return None
    return "needs the Linux test container: run tests/linux/run.sh"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    reason = _outside_container_reason()
    for item in items:
        if item.path.is_relative_to(LINUX_TESTS):
            item.add_marker(pytest.mark.linux)
        if reason is not None and item.get_closest_marker("linux"):
            item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture(scope="session")
def linux_container() -> None:
    """Stop a test that changes the system but was not marked `linux`."""
    reason = _outside_container_reason()
    if reason is not None:
        pytest.fail(f"refusing to run: {reason}", pytrace=False)
