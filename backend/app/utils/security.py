"""Shared request safety helpers."""

import os
import re

from slowapi import Limiter
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address)


def sanitize_filename(filename: str, max_length: int = 255) -> str:
    """A display-safe base name: no separators, no control or markup characters."""
    name = re.sub(r"[^\w\s.()&,'+-]", "", os.path.basename(filename))
    name = re.sub(r"\s+", " ", name).strip()
    stem, suffix = os.path.splitext(name)
    return (stem[: max_length - len(suffix)] + suffix) or "document"
