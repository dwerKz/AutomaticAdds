"""Assembles the final ads from generated media."""
from __future__ import annotations

import tempfile
from pathlib import Path

from video_ads.config import SETTINGS
from video_ads.files import safe_filename, sha256_bytes
from video_ads.quality.technical import video_qa


def assemble_generated_ads(generated, campaign, bgm=None, video_speed=None, audio_speed=None, burn_subtitles=None):
    """Build the final master of every ad. Speeds default to the configured ones (video 1.5x; voice
    speed-up = SETTINGS.assembly_audio_speed)."""
    from video_ads.media.captions import burn_captions, caption_cues, speech_intervals
    from video_ads.media.subtitles import srt_from_cues
    from video_ads.media.probe import media_duration
    from video_ads.media.assembly import assemble_ad

    video_speed = float(video_speed or SETTINGS.speed)
    audio_speed = float(audio_speed or SETTINGS.assembly_audio_speed)
    burn = SETTINGS.burn_subtitles if burn_subtitles is None else bool(burn_subtitles)
    scripts = {s.get("id"): s.get("script", "") for s in campaign.scripts}
    used = {i for ad in campaign.ads for i in [ad.hook_id, *ad.body_ids]}
    missing = sorted(used - set(generated["videos"]))
    if missing:
        raise RuntimeError(f"Videosle {', '.join(missing)} lipsesc (generarea lor a esuat). Ruleaza din nou Pasul 1 "
                           "si 2, sau regenereaza textele lor in tabul Input.")
    waiting = sorted(i for i in used if generated["videos"].get(i, {}).get("needs_review")
                     or generated["videos"].get(i, {}).get("rejected"))
    if waiting:
        raise RuntimeError(f"Videosle {', '.join(waiting)} trebuie Verified in tabul Generation (accepta sau "
                           "refa) inainte de asamblare.")
    masters = {}
    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        bgm_path = None
        if bgm:
            bgm_path = td / safe_filename(bgm.get("name") or "bgm.mp3")
            bgm_path.write_bytes(bgm["data"])
        for ad in campaign.ads:
            hook = generated["videos"][ad.hook_id]
            hp = td / hook["name"]
            hp.write_bytes(hook["data"])
            body_paths = []
            for bid in ad.body_ids:
                item = generated["videos"][bid]
                bp = td / item["name"]
                bp.write_bytes(item["data"])
                body_paths.append(str(bp))
            audio = generated["audio"][ad.tts_id]
            ap = td / audio["name"]
            ap.write_bytes(audio["data"])
            out = td / f"{ad.id}_MASTER_{SETTINGS.width}x{SETTINGS.height}_4x5_{video_speed:.2f}x.mp4"
            ok, msg = assemble_ad(str(hp), body_paths, str(ap), str(out), video_speed, audio_speed,
                                     str(bgm_path) if bgm_path else None)
            if not ok:
                raise RuntimeError(f"{ad.id}: {msg}")
            expected = (1 + len(ad.body_ids)) * SETTINGS.duration / video_speed
            q = video_qa(str(out), expected_duration=expected, tolerance=0.4, require_audio=True)
            if not q["pass"]:
                raise RuntimeError(f"{ad.id}: final master QA failed: {q}")
            # Captions come from the TTS script, timed on the spoken parts of the voice-over.
            limit = q.get("duration") or expected
            voice_speed = max(audio_speed, media_duration(ap) / limit)  # assembly may speed the voice up a little
            spoken = [(a / voice_speed, min(b / voice_speed, limit)) for a, b in speech_intervals(ap)
                      if a / voice_speed < limit]
            cues = caption_cues(scripts.get(ad.tts_id, ""), spoken)
            if burn and cues:
                captioned = out.with_name("captioned_" + out.name)
                burn_captions(out, cues, captioned, SETTINGS.width)
                q = video_qa(str(captioned), expected_duration=expected, tolerance=0.4, require_audio=True)
                if not q["pass"]:
                    raise RuntimeError(f"{ad.id}: captioned master QA failed: {q}")
                captioned.replace(out)
            data = out.read_bytes()
            # what an approval refers to: exactly these clips, this voice, this music and these settings
            parts = [generated["videos"][i]["sha256"] for i in [ad.hook_id, *ad.body_ids]]
            parts += [audio["sha256"], sha256_bytes(bgm["data"]) if bgm else "", f"{video_speed}", f"{audio_speed}",
                      f"{burn}", scripts.get(ad.tts_id, "")]
            masters[ad.id] = {"data": data, "name": out.name, "sha256": sha256_bytes(data), "qa": q,
                              "angle": ad.angle, "fingerprint": sha256_bytes("|".join(parts).encode("utf-8"))}
            if cues:
                masters[ad.id]["srt_data"] = srt_from_cues(cues).encode("utf-8")
                masters[ad.id]["srt_name"] = out.name.replace(".mp4", ".srt")
    return masters
