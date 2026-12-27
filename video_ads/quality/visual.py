"""Visual QA for generated videos: cheap OpenCV heuristics plus optional semantic check with a vision model."""
from __future__ import annotations

import base64
import json
import re

from video_ads.config import SETTINGS


# Semantic answers that block a video when the model reports them as False.
_SEMANTIC_MUST_BE_TRUE = ("product_identity", "product_visible", "hands_faces_ok",
                          "single_continuous_action", "no_scene_cuts")


def sample_video_frames(path, every=1.0, max_frames=6):
    """Return up to `max_frames` BGR frames spaced roughly `every` seconds apart (empty list on failure)."""
    cap = None
    try:
        import cv2

        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            return []
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        step = max(1, int(round(every * fps)))
        frames = []
        if n > 0:
            for idx in range(0, n, step):
                if len(frames) >= max_frames:
                    break
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, frame = cap.read()
                if ok:
                    frames.append(frame)
        else:  # frame count unknown (some containers): read sequentially
            idx = 0
            while len(frames) < max_frames:
                ok, frame = cap.read()
                if not ok:
                    break
                if idx % step == 0:
                    frames.append(frame)
                idx += 1
        return frames
    except Exception:
        return []
    finally:
        if cap is not None:
            cap.release()


def heuristic_visual_qa(path):
    try:
        import cv2
    except ImportError:
        # Fail closed (never fake a pass) but say WHY instead of the misleading "could not sample video".
        return {"pass": False, "score": 0, "sample_count": 0, "checker_failed": True,
                "issues": ["opencv-python-headless is not installed: video frames cannot be sampled"]}
    frames = sample_video_frames(path, every=0.75, max_frames=8)
    if not frames:
        return {"pass": False, "score": 0, "sample_count": 0, "checker_failed": True, "issues": ["could not sample video"]}
    try:
        import numpy as np

        gray = [cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (160, 200)) for f in frames]
        diffs = [float(np.mean(cv2.absdiff(gray[i], gray[i - 1]))) for i in range(1, len(gray))]
        # Large whole-frame jumps are a useful proxy for cuts; near-zero throughout suggests frozen output.
        cuts = sum(d > 55 for d in diffs)
        mean_diff = sum(diffs) / len(diffs) if diffs else 0
        black = sum(float(np.mean(g)) < 12 for g in gray)
        issues = []
        if cuts:
            issues.append(f"possible scene cut(s): {cuts}")
        if diffs and mean_diff < 0.8:
            issues.append("video appears nearly frozen")
        if black:
            issues.append(f"black/near-black sampled frame(s): {black}")
        score = max(0, 100 - cuts * 35 - (35 if diffs and mean_diff < 0.8 else 0) - black * 20)
        return {"pass": not issues, "score": score, "sample_count": len(frames),
                "mean_frame_delta": round(mean_diff, 2), "issues": issues}
    except Exception as e:
        return {"pass": False, "score": 0, "sample_count": len(frames), "checker_failed": True,  # needs a person
                "issues": [f"automatic check failed: {e}"]}


def _frame_data_urls(path, max_frames=4):
    frames = sample_video_frames(path, every=1.25, max_frames=max_frames)
    if not frames:
        return []
    import cv2

    out = []
    for frame in frames:
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        if ok:
            out.append("data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode())
    return out


def _parse_json_object(text: str) -> dict:
    """Parse a JSON object from a model reply, tolerating ```json fences and surrounding prose."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        data = json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise
        data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise ValueError("model reply is not a JSON object")
    return data


_QA_PROMPT = (
    "Act as strict video-ad QA. The first image is the product reference; the others are frames of a video. "
    "Return JSON only with keys pass (bool), product_identity (bool), product_visible (bool), hands_faces_ok (bool), "
    "single_continuous_action (bool), no_scene_cuts (bool), score (0-100), issues (array of short strings). "
    "Fail if product shape/colors/labels visibly change, product disappears, hands/faces are clearly deformed, "
    "or there is a cut/multi-shot.")


def _ask_openai(model, images):
    from openai import OpenAI

    content = [{"type": "text", "text": _QA_PROMPT}]
    content += [{"type": "image_url", "image_url": {"url": url}} for url in images]
    reply = OpenAI(api_key=SETTINGS.openai_api_key).chat.completions.create(
        model=model or SETTINGS.vision_model, response_format={"type": "json_object"},
        messages=[{"role": "user", "content": content}])  # no `temperature`: only the default is accepted
    return reply.choices[0].message.content


def _ask_gemini(images):
    from video_ads.providers import gemini

    parts = [{"type": "text", "text": _QA_PROMPT}]
    parts += [{"type": "image", "data": url.split(",", 1)[1], "mime_type": "image/jpeg"} for url in images]
    data = gemini._post_interaction(SETTINGS.gemini_api_key, {
        "model": SETTINGS.gemini_vision_model, "input": parts,
        "response_format": {"type": "text", "mime_type": "application/json"}}, timeout=180)
    return "".join(block.get("text", "") for step in data.get("steps", []) if step.get("type") == "model_output"
                   for block in step.get("content", []) if block.get("type") == "text") or data.get("output_text", "")


def vision_model_qa(reference_image_bytes, video_path, model=None):
    """Optional semantic QA with OpenAI, else Gemini. Without either it is unavailable (non-blocking)."""
    if not (SETTINGS.openai_api_key or (SETTINGS.gemini_api_key and SETTINGS.gemini_vision_model)):
        return {"available": False, "pass": None, "note": "no vision model configured; semantic visual QA skipped."}
    try:
        images = ["data:image/jpeg;base64," + base64.b64encode(reference_image_bytes).decode()]
        images += _frame_data_urls(video_path)
        text = _ask_openai(model, images) if SETTINGS.openai_api_key else _ask_gemini(images)
        data = _parse_json_object(text)
        data["available"] = True
        return data
    except Exception as e:
        return {"available": False, "pass": None, "note": f"semantic visual QA unavailable: {e}"}


def visual_contract(path, reference_image_bytes=None, strict=False):
    heuristic = heuristic_visual_qa(path)
    semantic = (vision_model_qa(reference_image_bytes, path) if reference_image_bytes
                else {"available": False, "pass": None, "note": "no reference image"})
    # The model may answer pass=true while flagging a specific criterion as false: treat that as a failure too.
    blocking_semantic = semantic.get("pass") is False or (
        semantic.get("available") and any(semantic.get(k) is False for k in _SEMANTIC_MUST_BE_TRUE))
    strict_missing = strict and not semantic.get("available", False)
    passed = heuristic.get("pass", False) and not blocking_semantic and not strict_missing
    issues = list(heuristic.get("issues", []))
    if blocking_semantic:
        issues += [f"semantic QA: {i}" for i in semantic.get("issues", [])] or ["semantic QA failed"]
    if strict_missing:
        issues.append("strict semantic visual QA unavailable")
    # a checker that cannot run is not a defect of the clip: paying for a repair would not help
    return {"pass": passed, "checker_failed": bool(heuristic.get("checker_failed") or (strict_missing and heuristic.get("pass"))),
            "heuristic": heuristic, "semantic": semantic,
            "sample_count": heuristic.get("sample_count", 0), "issues": issues}
