"""Recognize passwords and tokens in repository addresses, and hide them in text.

Records from before version 2.0.0 may contain them. Only commands that really run, live records
and Git get them. Everything that a person may read goes through `hide_credentials`.
"""

from __future__ import annotations

import re

HIDDEN = "<hidden>"

# A user name alone counts in https://, where it is often a token. In ssh:// it is normal.
_USER_INFO = re.compile(r"(?<!ssh)://[^/\s]*@|(?<=ssh)://[^/\s:]*:[^/\s]*@", re.IGNORECASE)
# pathlib writes "//" as "/", so errors about files show addresses in this form.
_USER_INFO_IN_PATH = re.compile(r"(?<=http):/[^/\s]+@|(?<=https):/[^/\s]+@", re.IGNORECASE)
# user:password@host:path and user:password@host/path. Git reads the first part as the host,
# so these never worked, but a record may contain them.
_USER_INFO_WITHOUT_SCHEME = re.compile(r"""(?<![^\s'"])[^\s/@:'"]+:[^\s/@]+@(?=[^\s/@:]+[:/])""")
_QUERY = re.compile(r"(https?://?[^\s?]*\?)\S+", re.IGNORECASE)


def hide_credentials(text: str) -> str:
    """Replace the credentials of all repository addresses in a text."""
    text = _USER_INFO.sub(f"://{HIDDEN}@", text)
    text = _USER_INFO_IN_PATH.sub(f":/{HIDDEN}@", text)
    # Keeps the form of the address, so that a record in a preview directory still loads.
    text = _USER_INFO_WITHOUT_SCHEME.sub(f"hidden:{HIDDEN}@", text)
    return _QUERY.sub(rf"\g<1>{HIDDEN}", text)


def has_credentials(source: str) -> bool:
    """Tell whether an address contains a credential, or is the result of hiding one."""
    return HIDDEN in source or hide_credentials(source) != source
