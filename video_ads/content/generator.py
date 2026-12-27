"""Creative package generation (OpenAI, with deterministic fallback)."""
from __future__ import annotations

import json
import re

from video_ads.config import SETTINGS
from video_ads.content.claims import package_claims_qa
from video_ads.content.fallback_templates import build_fallback_package
from video_ads.content.rules import _script_words
from video_ads.content.rules import items_with_minors
from video_ads.content.rules import BODY_SPECS, _normalize, body_count, validate_package

try:
    from openai import OpenAI
except ImportError:  # the app still works with the deterministic fallback
    OpenAI = None



MAX_LLM_ATTEMPTS = 2

_SYSTEM_PROMPT = """You write the creative package of vertical UGC video ads.
Return ONLY one JSON object with exactly these keys and field names:
{"hooks": [{"id": "HOOK_01", "marketing_angle": "...", "image_prompt": "...", "video_prompt": "..."}],
 "body_pool": [{"id": "BODY_01", "type": "close-up", "image_prompt": "...", "video_prompt": "..."}],
 "negative_prompt": "...",
 "tts_scripts": [{"id": "TTS_01", "ad": 1, "marketing_angle": "...", "script": "..."}]}

Rules:
- exactly N_ads hooks, N_ads tts_scripts and N_body items in body_pool.
- image_prompt and video_prompt are in English; script is in Romanian, 33 to 37 words.
- format 1080x1350 (4:5). Every video is one simple fluid 5-second action. The product is always clearly
  visible and actively used.
- a different marketing_angle for each ad.
- body_pool: at least 3 items with type "close-up"; every video_prompt is different; across the prompts use
  the words senior and middle-aged, and include indoor, outdoor and nature settings.
- negative_prompt is one common text under 500 characters.
- never invent product claims: no numbers that are not in the product data, and no absolute words
  (best, guaranteed, miracle and their Romanian equivalents)."""


_RETIRED_MODELS = ("gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-5-pro", "o3", "o3-pro")  # removed 2026-12-11


def retired_model_warning(model: str) -> str:
    """A message when the configured OpenAI model no longer exists, else ''."""
    name = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", (model or "").strip())
    if name not in _RETIRED_MODELS:
        return ""
    return f"Modelul OpenAI «{name}» a fost retras. Pune OPENAI_MODEL=gpt-6.2-sol in .env."


def _system_prompt() -> str:
    people = ("body_pool prompts must also use the words child and family." if SETTINGS.allow_minors else
              "Every person shown is clearly an adult over 25: never show or mention children, teenagers or "
              "families with children.")
    base = _SYSTEM_PROMPT.replace("1080x1350 (4:5)", f"{SETTINGS.width}x{SETTINGS.height} ({SETTINGS.aspect})")
    return f"{base}\n- {people}"


def _request_openai_package(product, trends, n, feedback=""):
    client = OpenAI(api_key=SETTINGS.openai_api_key, timeout=180)
    bc = body_count(n)
    req = {"product": product, "trends": trends, "N_ads": n, "N_body": bc}
    messages = [{"role": "system", "content": _system_prompt()},
                {"role": "user", "content": json.dumps(req, ensure_ascii=False)}]
    if feedback:
        messages.append({"role": "user", "content": "Your previous answer was rejected: " + feedback +
                         " Return a corrected JSON object that fixes this."})
    # No `temperature`: GPT-5-family models only accept the default value and answer HTTP 400 otherwise.
    r = client.chat.completions.create(model=SETTINGS.openai_model, response_format={"type": "json_object"},
                                       messages=messages)
    content = r.choices[0].message.content
    if not content:
        raise ValueError("The model returned an empty answer.")
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("The model answer is not a JSON object.")
    data = _normalize(data)
    validate_package(data, n)
    if not SETTINGS.allow_minors and items_with_minors(data):
        raise ValueError(f"These items show minors, which is not allowed: {items_with_minors(data)}")
    wrong = [s["id"] for s in data["tts_scripts"] if not 30 <= _script_words(s["script"]) <= 39]
    if wrong:
        raise ValueError(f"Scripts {wrong} must have 33 to 37 words so that the voice fits the video.")
    claims = package_claims_qa(data, product)
    if not claims["pass"]:
        raise ValueError("Unsupported TTS claims: " + "; ".join(claims["issues"]))
    data["claims_qa"] = claims
    data["source"] = "OpenAI"
    data["body_count"] = bc
    return data


def generate_package(product, trends, n):
    """OpenAI package when configured (up to 2 attempts, feeding the rejection reason back), else fallback.

    If OpenAI is configured but fails, the deterministic fallback is returned together with a visible
    `warnings` list instead of crashing the whole page with a traceback.
    """
    if not SETTINGS.openai_api_key or OpenAI is None:
        return build_fallback_package(product, trends, n)
    warnings, feedback = [], ""
    for attempt in range(1, MAX_LLM_ATTEMPTS + 1):
        try:
            return _request_openai_package(product, trends, n, feedback)
        except (ValueError, json.JSONDecodeError) as e:  # bad/unusable content: worth one corrective retry
            feedback = str(e)[:600]
            warnings.append(f"OpenAI attempt {attempt}: {feedback}")
        except Exception as e:  # auth, quota, network...: retrying the same call will not help
            warnings.append(f"OpenAI error: {type(e).__name__}: {str(e)[:300]}")
            break
    data = build_fallback_package(product, trends, n)
    data["source"] = "deterministic fallback (OpenAI failed)"
    data["warnings"] = warnings + ["OpenAI did not produce a valid package; the deterministic fallback was used."]
    return data


def regenerate_item(product, kind, index, n, trends=None, variant=0, current_package=None):
    """Return a new hook/body/TTS item for position `index`.

    * The id of the replaced item is preserved so the campaign references stay valid.
    * With the deterministic generator the slot tables are rotated until the item really differs.
      A body keeps its context type (senior, child,
      family, ...) so the pool never loses a required coverage group.
    * When `current_package` is given, the package WITH the new item must still pass validate_package;
      otherwise another candidate is tried and finally a ValueError explains why nothing fit.
    """
    import copy

    key = {"hook": "hooks", "body": "body_pool", "tts": "tts_scripts"}.get(kind)
    if key is None:
        raise ValueError("Unknown item type")
    current = (current_package or {}).get(key, [])
    field_name = "script" if kind == "tts" else "video_prompt"
    step = len(BODY_SPECS) if kind == "body" else 1  # same body type, different camera/clothes/light
    uses_llm = bool(SETTINGS.openai_api_key and OpenAI is not None)
    tries = 3 if uses_llm else 12
    last_error = "no candidate produced"
    for t in range(tries):
        package = (generate_package(product, trends or [], n) if uses_llm
                   else build_fallback_package(product, trends or [], n, variant=(int(variant) + t + 1) * step))
        items = package[key]
        if index >= len(items) and index >= len(current):
            raise IndexError("Item index out of range")
        candidate = dict(items[index % len(items)])  # a saved package may be longer than a new one
        if current and index < len(current):
            old = current[index]
            if str(old.get(field_name)) == str(candidate.get(field_name)):
                last_error = "the candidate is identical to the current item"
                continue
            candidate["id"] = old.get("id", candidate.get("id"))
            if kind == "tts":
                candidate["ad"] = old.get("ad", candidate.get("ad"))
            if kind == "body" and old.get("type") and not uses_llm:
                candidate["type"] = old["type"]
        if current_package:
            trial = copy.deepcopy(current_package)
            trial[key][index] = candidate
            try:
                validate_package(trial, n)
            except ValueError as e:
                last_error = str(e)
                continue
        return candidate
    raise ValueError(f"Could not regenerate the item: {last_error}")
