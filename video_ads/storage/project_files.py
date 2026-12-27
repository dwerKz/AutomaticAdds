"""Saving and reopening a project: the package plus the uploaded photo and voice."""
from __future__ import annotations

from pathlib import Path

from video_ads.config import SETTINGS
from video_ads.files import safe_filename, sha256_bytes

INPUT_KEYS = ("product_image", "voice_reference")


def _store(item: dict) -> dict:
    digest = sha256_bytes(item["data"])
    name = safe_filename(item["name"])
    folder = Path(SETTINGS.project_files_path)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{digest}{Path(name).suffix}"
    if not path.is_file() or sha256_bytes(path.read_bytes()) != digest:
        path.write_bytes(item["data"])
    return {"name": item["name"], "sha256": digest, "file": path.name}


def snapshot_project(product, package, trends, media: dict) -> dict:
    return {"product": product, "package": package, "trends": trends,
            "inputs": {key: _store(media[key]) for key in INPUT_KEYS if media.get(key)}}


def restore_project(payload: dict) -> dict:
    """Also reads projects saved by earlier versions, which have no stored inputs."""
    package = payload.get("package")
    if not package:
        raise ValueError("Versiunea salvata nu contine un pachet.")
    if "body_pool" in package:
        package["bodies"] = package["body_pool"]  # one list again, so that regenerating updates both names
    if "tts_scripts" in package:
        package["scripts"] = package["tts_scripts"]
    media = {}
    for key, ref in (payload.get("inputs") or {}).items():
        path = Path(SETTINGS.project_files_path) / safe_filename(ref.get("file", ""))
        if path.is_file() and sha256_bytes(path.read_bytes()) == ref.get("sha256"):
            media[key] = {"name": ref["name"], "data": path.read_bytes()}
    return {"product": payload.get("product"), "package": package, "trends": payload.get("trends") or [],
            "media": media, "missing": [key for key in INPUT_KEYS if key not in media]}
