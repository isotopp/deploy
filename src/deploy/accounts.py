"""Tell accounts that may own a site from those that belong to the system."""

from __future__ import annotations

import pwd
import re
from pathlib import Path

from .errors import AdoptPreflightError

LOGIN_DEFS = Path("/etc/login.defs")
# The second is the account in the Apache configuration that `bootstrap-apache` writes.
_SYSTEM_ACCOUNTS = frozenset({"root", "apache"})


def refuse_system_account(username: str, *, live: bool) -> None:
    """Only a live run looks the account up, because a preview may run on another host."""
    if username in _SYSTEM_ACCOUNTS:
        raise AdoptPreflightError(
            f"{username} is a system account and cannot own a site. "
            "Use the account of a normal user."
        )
    if not live:
        return
    try:
        uid = pwd.getpwnam(username).pw_uid
    except KeyError:
        return  # ensure_adoptable_source_backed_target reports missing accounts.
    lowest, highest = _normal_user_range()
    if uid == 0 or not lowest <= uid <= highest:
        raise AdoptPreflightError(
            f"{username} is a system account and cannot own a site: its user ID {uid} is outside "
            f"the range for normal users on this host, {lowest} to {highest}. "
            "Use the account of a normal user."
        )


def _normal_user_range() -> tuple[int, int]:
    limits = {"UID_MIN": 1000, "UID_MAX": 60000}
    try:
        text = LOGIN_DEFS.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    for key, value in re.findall(r"^[ \t]*(UID_MIN|UID_MAX)[ \t]+([0-9]+)", text, re.MULTILINE):
        limits[key] = int(value)
    return limits["UID_MIN"], limits["UID_MAX"]
