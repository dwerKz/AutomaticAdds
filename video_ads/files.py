"""Small file helpers: safe names and checksums."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path


def safe_filename(name):
    """Return a harmless file name (no directories, no '..', only [A-Za-z0-9._-])."""
    name = Path(str(name).replace("\\", "/")).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    if name in ("", ".", ".."):
        name = "file"
    return name[:180]


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# Images
def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()
