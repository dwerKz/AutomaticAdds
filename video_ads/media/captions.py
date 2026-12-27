"""Burned-in captions, timed on the parts of the voice-over that contain speech."""
from __future__ import annotations

import re
import subprocess
import tempfile
from itertools import zip_longest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from video_ads.config import SETTINGS
from video_ads.media.probe import ffmpeg_exe, media_duration

FONT_PATH = Path(__file__).resolve().parent / "fonts" / "DejaVuSans-Bold.ttf"
CAPTION_HEIGHT = 0.72  # vertical centre, as a share of the frame: above the buttons of social apps


def speech_intervals(audio_path, noise_db: int = -35, min_silence: float = 0.25) -> list[tuple[float, float]]:
    """(start, end) of every stretch that is not silence."""
    total = media_duration(audio_path)
    run = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(audio_path), "-af",
         f"silencedetect=noise={noise_db}dB:d={min_silence}", "-f", "null", "-"],
        capture_output=True, timeout=120)
    log = run.stderr.decode(errors="ignore")
    starts = re.findall(r"silence_start: (-?[\d.]+)", log)
    ends = re.findall(r"silence_end: ([\d.]+)", log)
    position, intervals = 0.0, []
    for start, end in zip_longest(starts, ends, fillvalue=total):
        if max(0.0, float(start)) - position > 0.05:
            intervals.append((position, max(0.0, float(start))))
        position = float(end)
    if total - position > 0.05:
        intervals.append((position, total))
    return intervals or [(0.0, total)]


def caption_cues(text: str, intervals, words_per_caption: int = 4) -> list[tuple[float, float, str]]:
    """Spread the words over the speech (by character count); no caption spans a pause."""
    words = (text or "").split()
    speech = sum(end - start for start, end in intervals)
    if not words or speech <= 0:
        return []
    characters = sum(len(w) for w in words)
    cues, index, used, elapsed = [], 0, 0, 0.0
    for number, (start, end) in enumerate(intervals):
        elapsed += end - start
        quota = characters * elapsed / speech
        group = []
        while index < len(words) and (number == len(intervals) - 1 or used + len(words[index]) / 2 <= quota):
            group.append(words[index])
            used += len(words[index])
            index += 1
        if not group:
            continue
        per_char = (end - start) / sum(len(w) for w in group)
        moment = start
        for i in range(0, len(group), words_per_caption):
            chunk = group[i:i + words_per_caption]
            until = moment + per_char * sum(len(w) for w in chunk)
            cues.append((moment, until, " ".join(chunk)))
            moment = until
    return cues


def _render(text: str, frame_width: int) -> Image.Image:
    font = ImageFont.truetype(str(FONT_PATH), max(16, frame_width // 18))
    stroke = max(2, frame_width // 200)
    lines = [""]
    for word in text.split():
        candidate = f"{lines[-1]} {word}".strip()
        if lines[-1] and font.getlength(candidate) > frame_width * 0.84:
            lines.append(word)
        else:
            lines[-1] = candidate
    block = "\n".join(lines)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    box = probe.multiline_textbbox((0, 0), block, font=font, stroke_width=stroke, align="center")
    image = Image.new("RGBA", (int(box[2] - box[0]) + 2, int(box[3] - box[1]) + 2), (0, 0, 0, 0))
    ImageDraw.Draw(image).multiline_text((1 - box[0], 1 - box[1]), block, font=font, fill="white",
                                         stroke_width=stroke, stroke_fill="black", align="center")
    return image


def burn_captions(video_path, cues, out_path, frame_width: int) -> None:
    with tempfile.TemporaryDirectory() as td:
        command = [ffmpeg_exe(), "-y", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(video_path)]
        filters, last = [], "0:v"
        for i, (start, end, text) in enumerate(cues, 1):
            png = Path(td) / f"cue{i}.png"
            _render(text, frame_width).save(png)
            command += ["-i", str(png)]
            # on 9:16 the lower third is covered by the app's own buttons and text
            height = CAPTION_HEIGHT if SETTINGS.aspect == "4:5" else 0.66
            filters.append(f"[{last}][{i}:v]overlay=x=(W-w)/2:y=H*{height}-h/2:"
                           f"enable='between(t,{start:.3f},{end:.3f})'[v{i}]")
            last = f"v{i}"
        command += ["-filter_complex", ";".join(filters), "-map", f"[{last}]", "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "copy", "-movflags", "+faststart", str(out_path)]
        run = subprocess.run(command, capture_output=True, timeout=600)
        if run.returncode != 0:
            raise RuntimeError("Caption rendering failed: " + run.stderr.decode(errors="ignore")[-1000:])
