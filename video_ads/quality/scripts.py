"""Prompt and voice-over script checks."""
from __future__ import annotations

import re


RISKY = ('multiple actions','two actions','three actions','running and jumping','throwing and catching','complex choreography')

def _words(s): return re.findall(r"\b[\w'-]+\b", s or '')

def prompt_quality(item):
    text = f"{item.get('image_prompt','')} {item.get('video_prompt','')}".lower()
    checks = {
        'product_visible': any(x in text for x in ('product','foreground','clearly visible','visual priority')),
        'active_use': any(x in text for x in ('actively using','active use','using ','operates','demonstration')),
        'vertical_4_5': any(x in text for x in ('4:5', '9:16', '1080x1350', '1080x1920')),
        'single_action': any(x in text for x in ('only one','single action','one simple','one steady','no extra actions','no second action')),
        'continuity': any(x in text for x in ('start frame','continuation','exact start frame')),
        'no_text': any(x in text for x in ('no text','no added text','no watermark','without text')),
    }
    if any(x in text for x in RISKY): checks['risky_action'] = False
    else: checks['risky_action'] = True
    score = round(100 * sum(checks.values()) / len(checks), 1)
    return {'pass': score >= 85, 'score': score, 'checks': checks}

def tts_duration_estimate(text, speed=1.5, wpm=150):
    words = len(_words(text)); return round(words / (wpm * speed / 60), 2)

def script_qa(script, target_seconds=10.0, speed=1.5, tolerance=0.14):
    # Estimate after the final 1.50x speed-up. Actual generated audio QA remains authoritative.
    est = tts_duration_estimate(script, speed=speed)
    low=target_seconds*(1-tolerance); high=target_seconds  # never longer than the picture
    return {'estimated_seconds': est, 'target_seconds': target_seconds, 'pass': low <= est <= high,
            'allowed_seconds':[round(low,2),round(high,2)], 'words': len(_words(script)), 'speed': speed}

def package_creative_qa(package):
    issues=[]; items=[]
    for h in package.get('hooks',[]): items.append(('hook',h))
    for b in package.get('body_pool',package.get('bodies',[])): items.append(('body',b))
    prompt_results=[{'kind':k,'id':x.get('id'),'qa':prompt_quality(x)} for k,x in items]
    bad=[x for x in prompt_results if not x['qa']['pass']]
    if bad: issues.append(f'{len(bad)} prompturi sub pragul de calitate')
    tts=[]
    for s in package.get('tts_scripts',package.get('scripts',[])):
        q=script_qa(s.get('script','')); tts.append({'id':s.get('id'),'qa':q})
        if not q['pass']: issues.append(f"TTS {s.get('id')} estimat in afara duratei tinta")
    return {'pass': not issues, 'issues': issues, 'prompts':prompt_results, 'tts':tts}
