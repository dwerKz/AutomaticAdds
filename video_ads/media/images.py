"""Image inspection, normalisation and validation."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageOps

from video_ads.config import SETTINGS
from video_ads.files import sha256_bytes


def media_info(data, name):
    info = {"name": name, "bytes": len(data), "sha256": sha256_bytes(data), "extension": Path(name).suffix.lower()}
    try:
        with Image.open(io.BytesIO(data)) as im:
            info.update({"width": im.width, "height": im.height, "format": im.format,
                         "aspect": round(im.width / im.height, 4) if im.height else 0})
    except Exception:
        pass
    return info


def normalize_image_bytes(data, width=None, height=None, quality=95):
    """Center-crop/resize an image to the exact pipeline size (default 1080x1350) and return JPEG bytes."""
    width = width or SETTINGS.width
    height = height or SETTINGS.height
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)  # phone photos carry their orientation in EXIF
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))  # transparent PNG -> white, not black
        background.paste(rgba, mask=rgba.getchannel("A"))
        im = background
    else:
        im = im.convert("RGB")
    target = width / height
    ratio = im.width / im.height
    if ratio > target:
        new_w = int(round(im.height * target))
        left = max(0, (im.width - new_w) // 2)
        im = im.crop((left, 0, left + new_w, im.height))
    elif ratio < target:
        new_h = int(round(im.width / target))
        top = max(0, (im.height - new_h) // 2)
        im = im.crop((0, top, im.width, top + new_h))
    im = im.resize((width, height), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=quality, optimize=True)
    return out.getvalue()


def validate_image(data):
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.width, im.height
        ratio = w / h
        ok = abs(ratio - 0.8) < 0.015 and w >= 1080 and h >= 1350
        return {"ok": ok, "width": w, "height": h, "ratio": ratio,
                "message": "PASS" if ok else "REVIEW: expected 1080x1350 / 4:5"}
    except Exception as e:
        return {"ok": False, "message": f"FAIL: {e}"}
