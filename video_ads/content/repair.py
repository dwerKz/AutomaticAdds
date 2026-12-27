"""Guarded prompts and video repair instructions."""
from __future__ import annotations

from video_ads.config import SETTINGS
from video_ads.content.product_lock import product_lock_prompt


REPAIR_MAP = {
    'FAIL_PRODUCT': 'Preserve the exact supplied product reference. Do not alter shape, proportions, color, material, packaging or labels. Keep the product clearly visible in every frame.',
    'FAIL_HANDS': 'Simplify the movement to one slow, natural hand action. Keep hands anatomically stable; no extra, fused or repositioning fingers.',
    'FAIL_CAMERA': 'Lock the camera. No pan, orbit, zoom, rack focus or camera transition. Keep one stable continuous shot.',
    'FAIL_MULTI_SHOT': 'Single continuous unbroken shot only. No cuts, transitions, scene changes, time jumps or second action.',
    'FAIL_DURATION': 'Generate one continuous approximately 5-second action with no extra intro or outro.',
    'FAIL_RESOLUTION': 'Output exactly the requested pixel size in vertical composition.',
    'FAIL_AUDIO': 'Do not generate spoken dialogue or music; keep the scene visually focused for external TTS.',
    'FAIL_FROZEN': 'Keep one simple natural action moving continuously through the shot; do not freeze or hold a still frame for most of the clip.'
}

def repair_prompt(reason):
    return REPAIR_MAP.get(reason, 'Preserve everything that already works. Fix only the identified QA defect and keep the same product, composition and action.')

def diagnose_video_qa(technical, visual=None):
    reasons=[]
    technical=technical or {}
    # Only diagnose what was actually measured: when probing failed there is no duration/size to blame.
    if not technical.get('pass'):
        if 'duration' in technical and abs(float(technical.get('duration',0))-float(technical.get('expected_duration',5)))>0.35: reasons.append('FAIL_DURATION')
        if 'width' in technical and (technical.get('width') != SETTINGS.width or technical.get('height') != SETTINGS.height): reasons.append('FAIL_RESOLUTION')
    visual=visual or {}
    h=visual.get('heuristic',visual)
    for issue in h.get('issues',[]):
        low=issue.lower()
        if 'cut' in low: reasons.append('FAIL_MULTI_SHOT')
        if 'frozen' in low: reasons.append('FAIL_FROZEN')
    s=visual.get('semantic') or {}
    if s.get('available'):
        if s.get('product_identity') is False or s.get('product_visible') is False: reasons.append('FAIL_PRODUCT')
        if s.get('hands_faces_ok') is False: reasons.append('FAIL_HANDS')
        if s.get('single_continuous_action') is False or s.get('no_scene_cuts') is False: reasons.append('FAIL_MULTI_SHOT')
    return list(dict.fromkeys(reasons))


def in_output_format(prompt: str) -> str:
    """Prompts are written for 4:5 (the default, left untouched); rewrite them for a 9:16 campaign."""
    if SETTINGS.aspect == "4:5":
        return prompt
    prompt = prompt.replace("1080x1350", f"{SETTINGS.width}x{SETTINGS.height}").replace("4:5", SETTINGS.aspect)
    return f"{prompt}\nFormat: vertical {SETTINGS.aspect}, {SETTINGS.width}x{SETTINGS.height}."


def generation_instruction(prompt, lock):
    return f"{product_lock_prompt(lock)}\n\n{in_output_format(prompt.strip())}"

def repair_instruction(reason, lock, original_prompt=''):
    base=f"{product_lock_prompt(lock)}\n\n{repair_prompt(reason)}"
    return f"{base}\n\nORIGINAL ACTION TO PRESERVE:\n{in_output_format(original_prompt.strip())}" if original_prompt else base

def recommend_repair(video_qa, visual_qa=None):
    return diagnose_video_qa(video_qa, visual_qa)
