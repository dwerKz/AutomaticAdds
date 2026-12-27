"""Start frames through the Gemini Batch API; finished images go into the same cache as direct generation."""
from __future__ import annotations

import base64
import io
import json
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

from video_ads.config import SETTINGS
from video_ads.content.product_lock import build_product_lock, fingerprint_image
from video_ads.content.repair import generation_instruction
from video_ads.content.rules import items_with_minors
from video_ads.generation.budget import Budget
from video_ads.generation.orchestrator import _image_key, _reusable
from video_ads.media.images import normalize_image_bytes
from video_ads.providers.gemini_batch import GeminiBatchClient, make_inline_request
from video_ads.quality.technical import image_qa
from video_ads.storage.asset_registry import AssetRegistry, cache_id
from video_ads.storage.database import create_job, get_job, load_jobs, update_job

_STATE_TO_STATUS = {"JOB_STATE_PENDING": "queued", "JOB_STATE_RUNNING": "running",
                    "JOB_STATE_SUCCEEDED": "succeeded", "JOB_STATE_FAILED": "failed",
                    "JOB_STATE_CANCELLED": "cancelled", "JOB_STATE_EXPIRED": "expired"}
FINISHED = ("succeeded", "failed", "cancelled", "expired")


def _reference(data: bytes) -> bytes:
    """Downscaled JPEG: the photo is repeated in every request and inline batches are limited in size."""
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    image.thumbnail((1024, 1024))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=88)
    return out.getvalue()


def pending_batch_items(username: str) -> dict:
    """{item id: cache key} of the frames still waiting in a Batch job."""
    pending = {}
    for row in load_jobs(username):
        if row[1] == "gemini_batch" and row[2] not in FINISHED:
            items = json.loads(get_job(row[0])[4] or "{}").get("items", {})
            pending.update({item_id: meta["key"] for item_id, meta in items.items()})
    return pending


def waiting_in_batch(username: str, package: dict, product: dict, product_image: dict, model: str) -> list:
    """Ids of the current package's frames that a pending Batch job is already producing."""
    pending = set(pending_batch_items(username).values())
    if not pending:
        return []
    product = product or {}
    lock = build_product_lock(product.get("title", ""), product.get("url", ""),
                              fingerprint_image(product_image["data"])["sha256"])
    return [item["id"] for item in package["hooks"] + package["body_pool"]
            if _image_key(lock, item["id"], generation_instruction(item["image_prompt"], lock), model) in pending]


def submit_image_batch(username: str, package: dict, product: dict, product_image: dict, client) -> dict:
    product = product or {}
    if not SETTINGS.allow_minors and items_with_minors(package):
        raise ValueError(f"Elementele {', '.join(items_with_minors(package))} arata minori; nu le trimit.")
    pending = set(pending_batch_items(username).values())
    lock = build_product_lock(product.get("title", ""), product.get("url", ""),
                              fingerprint_image(product_image["data"])["sha256"])
    registry = AssetRegistry(SETTINGS.asset_registry_path)
    reference = _reference(product_image["data"])
    items, requests = {}, []
    for item in package["hooks"] + package["body_pool"]:
        prompt = generation_instruction(item["image_prompt"], lock)
        key = _image_key(lock, item["id"], prompt, client.model)
        if key in pending or _reusable(registry, item["id"], key):
            continue
        items[item["id"]] = {"key": key, "prompt": prompt}
        requests.append(make_inline_request(item["id"], prompt, reference=reference))
    if not requests:
        raise ValueError("Toate imagesle exista deja sau sunt in asteptare intr-un Batch; nu am ce trimite.")
    budget = Budget.from_settings(lock["source_sha256"] + "|" + product.get("url", ""))
    budget.charge(budget.estimate(images=len(requests)), "image")
    result = client.create_inline(requests)
    create_job(username, "gemini_batch", {"name": result.get("name"), "model": client.model,
                                          "product_sha": lock["source_sha256"], "items": items})
    return result


def _image_bytes(response: dict) -> bytes | None:
    for candidate in response.get("candidates", []):
        for part in (candidate.get("content") or {}).get("parts", []):
            data = (part.get("inlineData") or part.get("inline_data") or {}).get("data")
            if data:
                return base64.b64decode(data)
    return None


def _import_images(responses: list, job: dict) -> dict:
    registry = AssetRegistry(SETTINGS.asset_registry_path)
    order = list(job.get("items", {}))
    imported, failed = 0, []
    with tempfile.TemporaryDirectory() as td:
        for position, entry in enumerate(responses):
            item_id = (entry.get("metadata") or {}).get("key") or (order[position] if position < len(order) else "")
            meta = job.get("items", {}).get(item_id)
            raw = _image_bytes(entry.get("response") or {})
            if not meta or not raw:
                failed.append(item_id or f"#{position}")
                continue
            try:
                data = normalize_image_bytes(raw)
            except Exception:  # one broken image must not lose the whole import
                failed.append(item_id)
                continue
            path = Path(td) / "frame.jpg"
            path.write_bytes(data)
            qa = image_qa(str(path))
            if not qa["pass"]:
                failed.append(item_id)
                continue
            registry.register(asset_id=cache_id(item_id, meta["key"]), kind="image", data=data,
                              prompt=meta["prompt"], provider="GeminiBatchClient", model=job.get("model", ""),
                              status="approved", qa=qa,
                              meta={"extension": "jpg", "product_lock": job.get("product_sha", ""),
                                    "idempotency_key": meta["key"]})
            imported += 1
    return {"imported": imported, "failed": failed}


def refresh_batch_jobs(username: str, client) -> int:
    updated = 0
    for row in load_jobs(username):
        job_id, kind, status = row[0], row[1], row[2]
        if kind != "gemini_batch" or status in FINISHED:
            continue
        stored = get_job(job_id)
        payload = json.loads(stored[4] or "{}")
        name = payload.get("name") or json.loads(stored[5] or "{}").get("name")
        if not name:
            continue
        data = client.get(name)
        state = GeminiBatchClient.state(data)
        responses = GeminiBatchClient.inlined_responses(data)
        summary = {"name": name, "state": state, "responses": len(responses)}
        if state == "JOB_STATE_SUCCEEDED" and payload.get("items"):
            summary.update(_import_images(responses, payload))
        update_job(job_id, _STATE_TO_STATUS.get(state, state.lower() or status), result=summary)
        updated += 1
    return updated
