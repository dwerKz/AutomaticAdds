"""Voice timing, costs, review and safety. Fake providers only."""
import base64
import subprocess
from pathlib import Path

import numpy as np
import pytest
import requests

from test_app_ui import _button, _errors, _generate, _go, _wav, logged_in  # noqa: F401
from test_workflow import PRODUCT, Fakes, _ff, _inputs, _run, clips, isolated_registry  # noqa: F401
from video_ads.config import SETTINGS
from video_ads.content.fallback_templates import build_fallback_package
from video_ads.media.probe import ffmpeg_exe, media_duration


def _tone(path, *parts):
    """A voice file made of (frequency, seconds) pieces, so that its ending can be recognised."""
    args = []
    for frequency, seconds in parts:
        args += ["-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=24000:duration={seconds}"]
    graph = "".join(f"[{i}:a]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1"
    _ff(*args, "-filter_complex", graph, str(path))
    return Path(path)


def _heard(video, frequency):
    pcm = subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-i", str(video), "-f", "s16le", "-ac", "1",
                          "-ar", "8000", "-"], capture_output=True).stdout
    samples = np.frombuffer(pcm, np.int16).astype(float)
    for i in range(0, len(samples) - 800, 800):
        spectrum = np.abs(np.fft.rfft(samples[i:i + 800]))
        if abs(np.fft.rfftfreq(800, 1 / 8000)[spectrum.argmax()] - frequency) < 60:
            return True
    return False


def test_the_end_of_a_long_voice_is_heard_in_the_final_ad(clips, tmp_path):
    from video_ads.generation.voice import fit_voice
    from video_ads.media.assembly import assemble_ad

    voice = _tone(tmp_path / "v.wav", (300, 15.6), (1500, 1.0))
    data, extension, qa = fit_voice(voice.read_bytes(), ".wav", 10.0, 1.5, tmp_path, "x")
    assert qa["pass"] and qa["final_seconds"] <= 10.1
    fitted = tmp_path / f"fitted{extension}"
    fitted.write_bytes(data)
    clip = clips / "c.mp4"
    ok, message = assemble_ad(clip, [clip, clip], fitted, tmp_path / "m.mp4", 1.5, 1.5)
    assert ok, message
    assert _heard(tmp_path / "m.mp4", 1500) and media_duration(tmp_path / "m.mp4") < 10.2


def test_assembly_refuses_to_cut_a_voice(clips, tmp_path):
    from video_ads.media.assembly import assemble_ad

    voice = _tone(tmp_path / "v.wav", (300, 17.5))
    clip = clips / "c.mp4"
    ok, message = assemble_ad(clip, [clip, clip], voice, tmp_path / "m.mp4", 1.5, 1.5)
    assert not ok and "longer" in message


def test_template_and_openai_scripts_are_sized_to_fit_ten_seconds():
    from video_ads.content.generator import _SYSTEM_PROMPT
    from video_ads.quality.scripts import script_qa

    for description in (PRODUCT["description"], "", "Aspirator compact."):
        for s in build_fallback_package(dict(PRODUCT, description=description), [], 20)["tts_scripts"]:
            qa = script_qa(s["script"])
            assert qa["pass"] and qa["estimated_seconds"] <= 10.0, (qa, s["script"])
    assert "33 to 37 words" in _SYSTEM_PROMPT


def test_blocked_page_is_not_used_as_a_product_name(monkeypatch):
    from video_ads.sources import product_page

    monkeypatch.setattr(product_page, "_fetch_page",
                        lambda url: (b"<html><title>Just a moment...</title></html>", url))
    with pytest.raises(ValueError):
        product_page.fetch_product("https://x.ro/p")


def test_unreadable_page_needs_a_typed_name(logged_in, tmp_path, monkeypatch):
    from video_ads.sources import product_page

    def broken(url):
        raise ValueError("403")

    _wav(tmp_path / "ref.wav")
    at = logged_in
    _generate(at, tmp_path, 2)
    at.session_state["package"] = None
    monkeypatch.setattr(product_page, "fetch_product", broken)
    _button(at, "Generate package").click().run()
    assert at.session_state["package"] is None and any("numele produsului" in e for e in _errors(at))
    [t for t in at.text_input if t.label.startswith("Product name")][0].input("Fierbator Zeta")
    _button(at, "Generate package").click().run()
    assert "Fierbator Zeta" in at.session_state["package"]["tts_scripts"][0]["script"]


def test_images_already_waiting_in_a_batch_are_not_sent_again():
    from video_ads.generation.batch import pending_batch_items, submit_image_batch

    sent = []

    class Client:
        model = "img"

        def create_inline(self, items):
            sent.append(len(items))
            return {"name": "batches/dup"}

    package = build_fallback_package(PRODUCT, [], 1)
    image, _ = _inputs()
    submit_image_batch("dup-user", package, PRODUCT, image, Client())
    with pytest.raises(ValueError, match="asteptare"):
        submit_image_batch("dup-user", package, PRODUCT, image, Client())
    assert sent == [3] and set(pending_batch_items("dup-user")) == {"HOOK_01", "BODY_01", "BODY_02"}


def test_failing_clip_is_kept_for_review_instead_of_being_paid_again(clips, tmp_path):
    from video_ads.generation.assembly import assemble_generated_ads
    from video_ads.generation.orchestrator import accept_video, reject_video

    _ff("-f", "lavfi", "-i", "color=c=gray:size=1080x1350:rate=30", "-t", "5", "-pix_fmt", "yuv420p",
        str(tmp_path / "frozen.mp4"))
    fakes = Fakes(clips)
    videos = fakes.all[1]
    good = videos.generate_video

    def bad(*a, **k):
        fakes.calls["vid"] += 1
        return {"base64": base64.b64encode((tmp_path / "frozen.mp4").read_bytes()).decode()}

    videos.generate_video = bad
    out, _, package, campaign = _run(clips, fakes)
    assert set(out["needs_review"]) == set(out["videos"]) and not out["qa"]["pass"]
    with pytest.raises(RuntimeError, match="Verified"):
        assemble_generated_ads(out, campaign)
    fakes.calls.update(img=0, vid=0, tts=0)
    again, *_ = _run(clips, fakes, package=package)
    assert fakes.calls["vid"] == 0 and again["needs_review"]
    for item in list(again["videos"]):
        accept_video(again, item)
    assert not again["needs_review"] and again["qa"]["pass"]
    reject_video(again, "HOOK_01")
    videos.generate_video = good
    fresh, *_ = _run(clips, fakes, package=package)
    assert fakes.calls["vid"] == 1 and not fresh["needs_review"]


def test_last_session_can_be_resumed(logged_in, tmp_path):
    _wav(tmp_path / "ref.wav")
    at = logged_in
    package = _generate(at, tmp_path, 2)
    at.session_state["package"] = None
    at.session_state["media"] = {}
    at.run()
    _button(at, "Resume last session").click().run()
    assert at.session_state["package"]["hooks"] == package["hooks"]
    assert "product_image" in at.session_state["media"] and not _errors(at)


def _gemini_post(monkeypatch, outcome):
    from video_ads.providers import gemini
    from video_ads.retry import retry_call, safe_to_resend

    calls = []

    def request(*a, **k):
        calls.append(1)
        if isinstance(outcome, Exception):
            raise outcome

        class R:
            ok, status_code, text = False, outcome, "x"

        return R()

    monkeypatch.setattr(gemini.requests, "request", request)
    with pytest.raises(gemini.GeminiError):
        retry_call(lambda: gemini._post_interaction("k", {}), attempts=3, base_delay=0, should_retry=safe_to_resend)
    return len(calls)


@pytest.mark.parametrize("outcome,expected", [(requests.ReadTimeout("t"), 1), (500, 1), (429, 3), (503, 3),
                                              (requests.ConnectTimeout("t"), 3)])
def test_paid_retry_policy(monkeypatch, outcome, expected):
    assert _gemini_post(monkeypatch, outcome) == expected


@pytest.mark.parametrize("status", ["failed", "running"])
def test_custom_provider_never_submits_the_job_twice_after_accepting_it(monkeypatch, status):
    from video_ads.providers import http as http_client

    posts = []

    class Response:
        ok, status_code, text = True, 200, ""

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    class Session:
        def post(self, *a, **k):
            posts.append(1)
            return Response({"id": "j1", "status": "queued"})

        def get(self, *a, **k):
            return Response({"status": status})

    monkeypatch.setenv("T2_URL", "http://x")
    client = http_client.HttpJsonClient("T2_URL", "T2_KEY")
    client.session = Session()
    with pytest.raises(http_client.ProviderError):
        client.generate_with_retry({}, attempts=3, poll_timeout=0.01)
    assert posts == [1]


def test_gemini_video_asks_for_five_seconds(monkeypatch):
    from video_ads.providers import gemini

    seen = {}
    monkeypatch.setattr(SETTINGS, "gemini_api_key", "k")
    monkeypatch.setattr(gemini, "_post_interaction", lambda key, payload, **k: seen.update(payload) or {
        "output_video": {"data": base64.b64encode(b"x").decode()}})
    monkeypatch.setattr(gemini, "_normalize_video", lambda data: data)
    gemini.GeminiVideoClient().generate_video(b"img", "do one thing")
    assert seen["response_format"]["duration"] == "5s"


def test_download_waits_until_the_file_is_active(monkeypatch):
    from video_ads.providers import gemini

    states, log = ["PROCESSING", "ACTIVE"], []

    class Response:
        ok, status_code, text, content = True, 200, "", b"video"

        def __init__(self, state=None):
            self.state = state

        def json(self):
            return {"state": self.state}

    def request(method, url, **k):
        log.append(url)
        return Response() if "download" in url else Response(states.pop(0))

    monkeypatch.setattr(gemini.requests, "request", request)
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    uri = "https://generativelanguage.googleapis.com/v1beta/files/abc:download?alt=media"
    assert gemini._download_uri("k", uri) == b"video"
    assert len(log) == 3 and log[-1] == uri


def test_budget_is_cumulative_per_product(clips, monkeypatch):
    from video_ads.generation.budget import Budget, reset_spent, spent_for

    for name, value in (("cost_image", 1.0), ("cost_video", 1.0), ("cost_tts", 1.0), ("budget_limit", 10.0)):
        monkeypatch.setattr(SETTINGS, name, value)
    product = dict(PRODUCT, url="https://x.ro/budget")
    out, *_ = _run(clips, product=product)
    scope = out["product_lock"]["source_sha256"] + "|" + product["url"]
    assert spent_for(scope) == 7.0 and Budget.from_settings(scope).spent == 7.0
    with pytest.raises(RuntimeError, match="budget"):
        _run(clips, product=dict(product, title="Alt titlu"))
    reset_spent(scope)
    assert spent_for(scope) == 0


def test_old_cached_media_can_be_removed(clips):
    from video_ads.storage.asset_registry import AssetRegistry

    _run(clips)
    registry = AssetRegistry(SETTINGS.asset_registry_path)
    files, size = registry.usage()
    assert files == 7 and size > 0
    assert registry.prune(older_than_days=1)[0] == 0
    assert registry.prune(older_than_days=0)[0] == 7 and registry.usage() == (0, 0)


def test_a_stranger_cannot_lock_the_admin_out():
    from video_ads.storage import database

    with database.db() as c:
        c.execute("INSERT OR REPLACE INTO users VALUES(?,?,?)", ("vic", database.password_hash("right"), "admin"))
    for _ in range(database.MAX_LOGIN_FAILURES):
        database.authenticate("vic", "wrong", "10.0.0.66")
    assert not database.authenticate("vic", "right", "10.0.0.66")
    assert database.authenticate("vic", "right", "192.168.1.2")


def test_product_identity_is_checked_with_gemini_without_openai(clips, monkeypatch):
    from video_ads.providers import gemini
    from video_ads.quality import visual

    answer = ('{"pass": false, "product_identity": false, "product_visible": true, "hands_faces_ok": true,'
              ' "single_continuous_action": true, "no_scene_cuts": true, "issues": ["other colour"]}')
    monkeypatch.setattr(SETTINGS, "openai_api_key", "")
    monkeypatch.setattr(SETTINGS, "gemini_api_key", "k")
    monkeypatch.setattr(gemini, "_post_interaction", lambda key, payload, **k: {
        "steps": [{"type": "model_output", "content": [{"type": "text", "text": answer}]}]})
    result = visual.visual_contract(str(clips / "c.mp4"), reference_image_bytes=b"jpg")
    assert result["semantic"]["available"] and not result["pass"]


def test_no_minors_by_default_and_optional_elsewhere(clips, monkeypatch):
    from video_ads.content.rules import items_with_minors, validate_package

    package = build_fallback_package(PRODUCT, [], 8)
    assert not items_with_minors(package)
    validate_package(package, 8)
    monkeypatch.setattr(SETTINGS, "allow_minors", True)
    with_children = build_fallback_package(PRODUCT, [], 8)
    assert items_with_minors(with_children)
    monkeypatch.setattr(SETTINGS, "allow_minors", False)
    fakes = Fakes(clips)
    with pytest.raises(ValueError, match="minori"):
        _run(clips, fakes, n=8, package=with_children)
    assert fakes.calls == {"img": 0, "vid": 0, "tts": 0}


def test_no_retired_openai_model_is_suggested():
    from video_ads.content.generator import retired_model_warning

    root = Path(__file__).resolve().parent.parent
    example = dict(line.split("=", 1) for line in (root / ".env.example").read_text().splitlines()
                   if "=" in line and not line.startswith("#"))
    assert not retired_model_warning(example["OPENAI_MODEL"])
    assert not retired_model_warning(type(SETTINGS).model_fields["openai_model"].default)
    assert "gpt-5" in retired_model_warning("gpt-5")


def test_video_fit_pad_keeps_the_whole_frame(tmp_path, monkeypatch):
    from PIL import Image

    from video_ads.providers.gemini import _normalize_video

    _ff("-f", "lavfi", "-i", "color=c=black:size=1080x1920:rate=30,drawbox=x=0:y=0:w=iw:h=120:color=white:t=fill",
        "-t", "5", "-pix_fmt", "yuv420p", str(tmp_path / "tall.mp4"))
    top = {}
    for mode in ("crop", "pad"):
        monkeypatch.setattr(SETTINGS, "video_fit", mode)
        (tmp_path / f"{mode}.mp4").write_bytes(_normalize_video((tmp_path / "tall.mp4").read_bytes()))
        _ff("-ss", "1", "-i", str(tmp_path / f"{mode}.mp4"), "-frames:v", "1", str(tmp_path / f"{mode}.png"))
        top[mode] = Image.open(tmp_path / f"{mode}.png").convert("L").getpixel((540, 20))
    assert top["crop"] < 40 < 200 < top["pad"]


def test_the_same_product_is_not_generated_twice_at_once(clips):
    from video_ads.generation.orchestrator import product_busy

    image, _ = _inputs()
    with product_busy(image["data"]):
        fakes = Fakes(clips)
        with pytest.raises(RuntimeError, match="deja"):
            _run(clips, fakes)
        assert fakes.calls["img"] == 0


def test_a_new_photo_replaces_the_old_one_without_extra_clicks(logged_in, tmp_path):
    import io

    from PIL import Image

    _wav(tmp_path / "ref.wav")
    at = logged_in
    _generate(at, tmp_path, 2)
    before = at.session_state["media"]["product_image"]["data"]
    _go(at, "product")
    other = io.BytesIO()
    Image.new("RGB", (1000, 1000), (200, 30, 30)).save(other, "JPEG")
    at.file_uploader[0].upload("other.jpg", other.getvalue(), "image/jpeg").run()
    assert at.session_state["media"]["product_image"]["data"] != before


def test_a_checker_that_cannot_run_does_not_trigger_paid_repairs(clips, monkeypatch):
    monkeypatch.setattr(SETTINGS, "strict_visual_qa", "1")  # strict, and no vision model to satisfy it
    out, fakes, *_ = _run(clips)
    assert fakes.calls["vid"] == len(out["videos"]) and out["needs_review"]


def test_a_clip_waiting_for_review_is_never_regenerated_by_itself(clips, tmp_path):
    from video_ads.generation.orchestrator import accept_video

    _ff("-f", "lavfi", "-i", "testsrc2=size=720x900:rate=30", "-t", "5", "-pix_fmt", "yuv420p", str(tmp_path / "s.mp4"))
    fakes = Fakes(clips)

    def wrong_size(*a, **k):
        fakes.calls["vid"] += 1
        return {"base64": base64.b64encode((tmp_path / "s.mp4").read_bytes()).decode()}

    fakes.all[1].generate_video = wrong_size
    out, _, package, _ = _run(clips, fakes)
    for expected_review in (True, False):
        fakes.calls.update(vid=0)
        again, *_ = _run(clips, fakes, package=package)
        assert fakes.calls["vid"] == 0 and bool(again["needs_review"]) is expected_review
        for item in list(again["needs_review"]):
            accept_video(again, item)


def test_a_failed_repair_keeps_the_clip_already_paid_for(clips, tmp_path):
    _ff("-f", "lavfi", "-i", "color=c=gray:size=1080x1350:rate=30", "-t", "5", "-pix_fmt", "yuv420p",
        str(tmp_path / "frozen.mp4"))
    fakes = Fakes(clips)
    seen = set()

    def once_then_down(image, prompt, negative, previous_interaction_id=None, repair_reason=None):
        fakes.calls["vid"] += 1
        if repair_reason:
            raise RuntimeError("provider down")
        return {"base64": base64.b64encode((tmp_path / "frozen.mp4").read_bytes()).decode()}

    fakes.all[1].generate_video = once_then_down
    out, *_ = _run(clips, fakes)
    assert out["needs_review"] and set(out["videos"]) == set(out["images"]) and not seen


def test_a_long_voice_loses_an_extra_sentence_before_the_call_to_action():
    from video_ads.content.fallback_templates import TTS_CLOSERS, TTS_FILLERS
    from video_ads.generation.voice import adjust_script

    text = f"Unu doi. Trei patru. {TTS_CLOSERS[0]} {TTS_FILLERS[0]}"
    shorter = adjust_script(text, too_short=False)
    assert TTS_CLOSERS[0] in shorter and TTS_FILLERS[0] not in shorter


def test_a_slightly_short_clip_speeds_the_voice_up_instead_of_cutting_it(clips, tmp_path):
    from video_ads.media.assembly import assemble_ad

    short = tmp_path / "short.mp4"
    _ff("-i", str(clips / "c.mp4"), "-t", "4.8", "-pix_fmt", "yuv420p", str(short))
    voice = _tone(tmp_path / "v.wav", (300, 13.9), (1500, 1.0))  # 9.93 s after 1.5x, the video lasts 9.6 s
    ok, message = assemble_ad(short, [short, short], voice, tmp_path / "m.mp4", 1.5, 1.5)
    assert ok, message
    assert _heard(tmp_path / "m.mp4", 1500)


def test_gemini_visual_check_can_be_switched_off(clips, monkeypatch):
    from video_ads.quality import visual

    monkeypatch.setattr(SETTINGS, "openai_api_key", "")
    monkeypatch.setattr(SETTINGS, "gemini_api_key", "k")
    monkeypatch.setattr(SETTINGS, "gemini_vision_model", "")
    assert not visual.vision_model_qa(b"jpg", clips / "c.mp4")["available"]


def test_review_redo_budget_and_cleanup_buttons_work(logged_in, tmp_path, monkeypatch):
    from test_app_ui import MOVING_1080

    from video_ads.ui import generation_tab

    _wav(tmp_path / "ref.wav")
    _ff("-f", "lavfi", "-i", "color=c=gray:size=1080x1350:rate=30", "-t", "5", "-pix_fmt", "yuv420p",
        str(tmp_path / "c.mp4"))  # frozen: every clip needs a person
    _ff("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000", "-t", "15", str(tmp_path / "good.wav"))
    fakes = Fakes(tmp_path)
    for name, provider in zip(("ImageProvider", "VideoProvider", "voice_provider"), fakes.all):
        monkeypatch.setattr(generation_tab, name, lambda provider=provider: provider)
    monkeypatch.setattr(generation_tab, "media_providers_configured",
                        lambda: {"image": True, "video": True, "tts": True})
    for name in ("cost_image", "cost_video", "cost_tts"):
        monkeypatch.setattr(SETTINGS, name, 1.0)
    at = logged_in
    _generate(at, tmp_path, 1)
    _button(at, "Step 1: Generate voice-overs and images").click().run()
    _button(at, "Step 2: Generate videos").click().run()
    assert not _errors(at), _errors(at)
    for key in ("ok_HOOK_01", "ok_BODY_01", "ok_BODY_02"):
        _button(at, key=key).click().run()
    _button(at, "Assemble ads").click().run()
    assert not _errors(at) and at.session_state["final_videos"]
    _button(at, key="redo_video_HOOK_01").click().run()
    assert not at.session_state["final_videos"] and "generated" not in at.session_state["media"]
    fakes.calls.update(img=0, vid=0, tts=0)
    _button(at, "Step 2: Generate videos").click().run()
    assert fakes.calls["img"] == 0 and fakes.calls["vid"] >= 1 and not _errors(at)
    _button(at, "Reset spend counter").click().run()
    assert not [b for b in at.button if b.label == "Reset spend counter"]
    _go(at, "projects")
    [c for c in at.checkbox if c.label.startswith("I understand")][0].check().run()
    [n for n in at.number_input if n.label.startswith("Delete")][0].set_value(0).run()
    _button(at, "Delete old media").click().run()
    assert any("Deleted" in s.value for s in at.success) and not _errors(at)
