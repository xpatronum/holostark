"""Reject likely credentials and contacts before making a workspace request."""

import re

KEY = re.compile(r"[\w][\w.-]{0,79}")
SENSITIVE = re.compile(
    r"(?i)(?<![a-z0-9])(?:bearer\s+|sk-[\w-]{8}|gh[pousr]_[\w-]{12}|github_pat_[\w-]{12})|"
    r"(?:password|token|secret|api[_-]?key|cookie|authorization)[\"']?\s*[:=]|"
    r"@|(?<![\w.-])\+?\d[\d ()-]{8,18}\d(?![\w.-])"
)
_METADATA = re.compile(r"(?i)[\x00-\x1f\x7f-\x9f\ud800-\udfff]|https?://|(?:^|\s)(?:[A-Z]:[\\/]|~?/|\.\.?/)|[{}]")


def public_metadata(value: str) -> str:
    if SENSITIVE.search(value) or _METADATA.search(value):
        raise ValueError("Expected public metadata")
    return value


def public_key(value: str) -> str:
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ValueError("Invalid workspace identifier")
    return public_metadata(value)
