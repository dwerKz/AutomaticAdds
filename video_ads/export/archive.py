"""Campaign ZIP creation and integrity Verifiedion."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from video_ads.files import sha256_file


def integrity_manifest(root):
    root = Path(root)
    rows = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != "integrity.json":
            rows.append({"path": p.relative_to(root).as_posix(), "sha256": sha256_file(p), "bytes": p.stat().st_size})
    return {"algorithm": "sha256", "files": rows}


def write_integrity(root):
    m = integrity_manifest(root)
    p = Path(root) / "integrity.json"
    p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    return m


def verify_zip(path):
    """Check the zip is readable, has no duplicate entries and that every file matches integrity.json."""
    with zipfile.ZipFile(path) as z:
        bad = z.testzip()
        if bad:
            return {"pass": False, "error": bad}
        names = z.namelist()
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            return {"pass": False, "error": f"duplicate entries in zip: {dupes}"}
        if "manifest.json" not in names or "integrity.json" not in names:
            return {"pass": False, "error": "missing manifest/integrity"}
        try:
            expected = json.loads(z.read("integrity.json").decode("utf-8"))["files"]
        except (ValueError, KeyError) as e:
            return {"pass": False, "error": f"integrity.json unreadable: {e}"}
        mismatched = []
        for row in expected:
            if row["path"] not in names:
                mismatched.append(f"{row['path']} (missing)")
            elif hashlib.sha256(z.read(row["path"])).hexdigest() != row["sha256"]:
                mismatched.append(row["path"])
        if mismatched:
            return {"pass": False, "error": f"hash mismatch: {mismatched[:5]}"}
    return {"pass": True, "files": len(names), "verified": len(expected)}


# Export zip
def build_campaign_zip(root, manifest, out):
    """Zip everything under `root`.

    A manifest.json already in `root` (covered by integrity.json) is used as is; `manifest` is the fallback.
    """
    root = Path(root).resolve()
    out = Path(out).resolve()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        names = set()
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.resolve() == out:
                continue
            arc = p.relative_to(root).as_posix()  # forward slashes on every OS
            z.write(p, arc)
            names.add(arc)
        if manifest is not None and "manifest.json" not in names:
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2, default=str))
