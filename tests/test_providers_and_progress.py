"""Failures, rate limits, export, ElevenLabs, 9:16 and progress."""
import base64
import io
import zipfile

import pytest

from test_app_ui import _button, _errors, _generate, _wav, logged_in  # noqa: F401
from test_workflow import PRODUCT, Fakes, _ff, _inputs, _run, clips, isolated_registry  # noqa: F401
from video_ads import retry
from video_ads.config import SETTINGS, Settings
from video_ads.content.fallback_templates import build_fallback_package
from video_ads.providers import gemini


def _blocking(fakes, kind, at_call):
    """Make the n-th image or video call fail the way a safety filter does."""
    provider = fakes.all[0 if kind == "img" else 1]
    name = "generate_image" if kind == "img" else "generate_video"
    real, seen = getattr(provider, name), []

    def call(*a, **k):
        seen.append(1)
        if len(seen) == at_call:
            raise gemini.GeminiError("Gemini HTTP 400: blocked by safety filters", status_code=400)
        return real(*a, **k)

    setattr(provider, name, call)


def test_a_blocked_image_is_named_and_the_others_are_kept(clips):
    fakes = Fakes(clips)
    _blocking(fakes, "img", 2)
    out, _, package, _ = _run(clips, fakes, stage="preview")
    assert len(out["images"]) == 2 and len(out["failed"]) == 1
    (item_id, message), = out["failed"].items()
    assert item_id.startswith(("HOOK", "BODY")) and "safety" in message and not out["qa"]["pass"]
    fakes.calls.update(img=0, vid=0, tts=0)
    again, *_ = _run(clips, fakes, package=package, stage="preview")
    assert fakes.calls["img"] == 1 and not again["failed"]


def test_a_blocked_video_leaves_the_other_clips_and_blocks_assembly(clips):
    from video_ads.generation.assembly import assemble_generated_ads

    fakes = Fakes(clips)
    _blocking(fakes, "vid", 1)
    out, _, _, campaign = _run(clips, fakes)
    assert len(out["videos"]) == 2 and len(out["failed"]) == 1 and not out["qa"]["pass"]
    with pytest.raises(RuntimeError, match="lipsesc"):
        assemble_generated_ads(out, campaign)


def test_a_rejected_key_still_stops_everything_at_once(clips):
    fakes = Fakes(clips)

    def denied(*a, **k):
        fakes.calls["img"] += 1
        raise gemini.GeminiError("Gemini HTTP 403: API key not valid", status_code=403)

    fakes.all[0].generate_image = denied
    with pytest.raises(gemini.GeminiError, match="403"):
        _run(clips, fakes, n=6)
    assert fakes.calls["img"] <= SETTINGS.max_parallel_jobs and fakes.calls["vid"] == 0


def test_rate_limits_are_waited_out(monkeypatch):
    waits, calls = [], []
    monkeypatch.setattr(retry.time, "sleep", waits.append)

    def limited():
        calls.append(1)
        raise gemini.GeminiError("429", status_code=429)

    with pytest.raises(gemini.GeminiError):
        retry.retry_call(limited, attempts=retry.PAID_ATTEMPTS, base_delay=retry.PAID_BASE_DELAY,
                         should_retry=retry.safe_to_resend)
    assert len(calls) == 5 and sum(waits) >= 70


@pytest.mark.parametrize("headers,body,expected", [({"Retry-After": "41"}, "", 41.0),
                                                   ({}, '{"retryDelay": "37s"}', 37.0), ({}, "no hint", None)])
def test_the_server_says_how_long_to_wait(monkeypatch, headers, body, expected):
    class Response:
        ok, status_code, text = False, 429, body

    Response.headers = headers
    monkeypatch.setattr(gemini.requests, "request", lambda *a, **k: Response())
    with pytest.raises(gemini.GeminiError) as caught:
        gemini._post_interaction("k", {})
    assert caught.value.retry_after == expected


def test_clips_that_could_not_be_verified_are_flagged_also_after_reuse(clips, monkeypatch):
    monkeypatch.setattr(SETTINGS, "gemini_api_key", "k")
    monkeypatch.setattr(SETTINGS, "openai_api_key", "")

    def down(*a, **k):
        raise gemini.GeminiError("Gemini HTTP 404: model not found", status_code=404)

    monkeypatch.setattr(gemini, "_post_interaction", down)
    out, _, package, _ = _run(clips)
    assert all("404" in item["unverified"] for item in out["videos"].values())
    again, *_ = _run(clips, package=package)
    assert all("404" in item["unverified"] for item in again["videos"].values())


def test_export_does_not_contain_the_voice_sample(logged_in, tmp_path):
    _wav(tmp_path / "ref.wav")
    at = logged_in
    _generate(at, tmp_path, 1)
    _button(at, key="apAD_01").click().run()
    _button(at, "Build archive").click().run()
    assert at.session_state["export_zip"], _errors(at)
    names = zipfile.ZipFile(io.BytesIO(at.session_state["export_zip"])).namelist()
    assert any("input_product_image" in n for n in names) and not any("voice_reference" in n for n in names)


class _Reply:
    def __init__(self, status=200, body=None, content=b"ID3audio"):
        self.status_code, self.ok, self.content, self.headers = status, status < 400, content, {}
        self._body, self.text = body or {}, str(body)

    def json(self):
        return self._body


def test_elevenlabs_clones_once_and_speaks_with_that_voice(monkeypatch, tmp_path):
    from video_ads.providers import elevenlabs
    from video_ads.providers.clients import media_providers_configured, voice_provider

    log, gone = [], []

    def post(url, **k):
        log.append((url, k))
        if url.endswith("/voices/add"):
            return _Reply(body={"voice_id": f"v{len([u for u, _ in log if u.endswith('/add')])}"})
        if gone:
            gone.pop()
            return _Reply(404, {"detail": "voice_not_found"})
        return _Reply()

    monkeypatch.setattr(elevenlabs.requests, "post", post)
    monkeypatch.setattr(SETTINGS, "elevenlabs_api_key", "xi")
    reference = tmp_path / "ref.wav"
    reference.write_bytes(b"sample-one")
    assert media_providers_configured()["tts"]
    voice = voice_provider()
    for text in ("Salut.", "Pa."):
        assert base64.b64decode(voice.generate_voice(text, str(reference))["base64"]) == b"ID3audio"
    assert [u.split("/v1/")[1].split("/")[0] for u, _ in log] == ["voices", "text-to-speech", "text-to-speech"]
    url, sent = log[-1]
    assert url.endswith("/text-to-speech/v1") and sent["headers"]["xi-api-key"] == "xi"
    assert sent["json"]["model_id"] == "eleven_multilingual_v2" and 0.7 <= sent["json"]["voice_settings"]["speed"] <= 1.2
    gone.append(True)  # the cloned voice was deleted in the ElevenLabs account
    voice.generate_voice("Iar.", str(reference))
    assert log[-1][0].endswith("/text-to-speech/v2")


def test_elevenlabs_errors_carry_what_the_retry_policy_needs(monkeypatch, tmp_path):
    from video_ads.providers import elevenlabs

    monkeypatch.setattr(elevenlabs.requests, "post", lambda url, **k: _Reply(429, {"detail": "slow down"}))
    monkeypatch.setattr(SETTINGS, "elevenlabs_api_key", "xi")
    monkeypatch.setattr(SETTINGS, "elevenlabs_voice_id", "ready-made")
    reference = tmp_path / "ref.wav"
    reference.write_bytes(b"x")
    with pytest.raises(elevenlabs.ElevenLabsError) as caught:
        elevenlabs.ElevenLabsVoice().generate_voice("Salut.", str(reference))
    assert retry.safe_to_resend(caught.value)


def test_vertical_format_changes_size_and_prompts_but_not_the_default_keys(monkeypatch):
    from video_ads.content.repair import generation_instruction

    tall = Settings(output_format="9:16", _env_file=None)
    assert (tall.width, tall.height, tall.aspect) == (1080, 1920, "9:16")
    prompt = "A woman, 1080x1350 vertical 4:5, holds the product."
    lock = {"rules": [], "source_sha256": "x", "product_name": "P"}
    default = generation_instruction(prompt, lock)
    assert "4:5" in default
    for name, value in (("output_format", "9:16"), ("height", 1920), ("aspect", "9:16")):
        monkeypatch.setattr(SETTINGS, name, value)
    vertical = generation_instruction(prompt, lock)
    assert "4:5" not in vertical and "1080x1920" in vertical and "9:16" in vertical


def test_a_vertical_campaign_ends_as_a_vertical_ad(clips, tmp_path, monkeypatch):
    from PIL import Image

    from video_ads.generation.assembly import assemble_generated_ads

    for name, value in (("output_format", "9:16"), ("height", 1920), ("aspect", "9:16")):
        monkeypatch.setattr(SETTINGS, name, value)
    _ff("-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30", "-t", "5", "-pix_fmt", "yuv420p",
        str(tmp_path / "tall.mp4"))
    fakes = Fakes(clips)

    def tall(*a, **k):
        return {"base64": base64.b64encode((tmp_path / "tall.mp4").read_bytes()).decode()}

    fakes.all[1].generate_video = tall
    out, _, _, campaign = _run(clips, fakes)
    assert out["qa"]["pass"], out.get("needs_review")
    master = assemble_generated_ads(out, campaign)["AD_01"]
    (tmp_path / "m.mp4").write_bytes(master["data"])
    _ff("-ss", "1", "-i", str(tmp_path / "m.mp4"), "-frames:v", "1", str(tmp_path / "f.png"))
    assert Image.open(tmp_path / "f.png").size == (1080, 1920)


def test_progress_reports_every_item_and_its_end(clips):
    from video_ads.generation.orchestrator import generate_media
    from video_ads.domain.campaign import make_campaign

    fakes, events = Fakes(clips), []
    _blocking(fakes, "vid", 1)
    package = build_fallback_package(PRODUCT, [], 1)
    image, voice = _inputs()
    generate_media(package, PRODUCT, image, voice, make_campaign(package, PRODUCT), *fakes.all,
                   progress=lambda item, state: events.append((item, state)))
    final = dict(events)
    assert set(final) == {"TTS_01", "HOOK_01", "BODY_01", "BODY_02"}
    assert sorted(s.split(":")[0] for s in final.values()) == sorted(
        ["esuat", "Completed", "Completed", "Completed"]
    )

def test_a_job_keeps_running_and_its_result_is_picked_up_after_a_rerun(logged_in, tmp_path):
    from video_ads.generation import jobs

    _wav(tmp_path / "ref.wav")
    at = logged_in
    package = _generate(at, tmp_path, 1)
    context = {"package": package, "product": at.session_state["product"], "media": dict(at.session_state["media"]),
               "campaign": at.session_state["campaign"], "trends": []}
    release = __import__("threading").Event()

    def work(progress):
        progress("HOOK_01", "imagine: se genereaza")
        release.wait(30)
        return {"images": {}, "videos": {}, "audio": {}, "failed": {}, "script_changes": {}, "reused": [],
                "campaign_id": context["campaign"].id, "qa": {"pass": False}}

    jobs.start("admin", work, "preview", context)
    with pytest.raises(RuntimeError, match="ruleaza"):
        jobs.start("admin", work, "preview", context)
    for _ in range(500):
        if jobs.get("admin").status:
            break
        release.wait(0.01)
    assert jobs.get("admin").status == {"HOOK_01": "imagine: se genereaza"}
    at.session_state["package"] = None  # as after a page refresh
    release.set()
    at.run()
    assert not _errors(at), _errors(at)
    assert at.session_state["package"] == package and "preview" in at.session_state["media"]
    assert jobs.get("admin") is None


def test_waiting_for_a_rate_limit_is_charged_once(clips, monkeypatch):
    from video_ads.generation.budget import Budget

    monkeypatch.setattr(retry.time, "sleep", lambda s: None)
    fakes, seen = Fakes(clips), []
    real = fakes.all[2].generate_voice

    def limited(*a):
        seen.append(1)
        if len(seen) < 3:
            raise gemini.GeminiError("429", status_code=429)
        return real(*a)

    fakes.all[2].generate_voice = limited
    budget = Budget(limit=100, image_unit=1, video_unit=1, tts_unit=1)
    _run(clips, fakes, budget=budget)
    assert len(seen) == 3 and budget.by_kind["tts"] == 1


def test_the_real_reason_is_reported_when_the_key_fails_at_the_voice(clips):
    fakes = Fakes(clips)

    def denied(*a):
        raise gemini.GeminiError("HTTP 401: invalid key", status_code=401)

    fakes.all[2].generate_voice = denied
    with pytest.raises(gemini.GeminiError, match="401"):
        _run(clips, fakes, n=8)


def test_a_result_for_a_replaced_photo_is_not_applied(logged_in, tmp_path):
    from video_ads.generation import jobs

    _wav(tmp_path / "ref.wav")
    at = logged_in
    package = _generate(at, tmp_path, 1)
    context = {"package": package, "product": at.session_state["product"], "trends": [],
               "media": {"product_image": {"name": "old.jpg", "data": b"another photo"}},
               "campaign": at.session_state["campaign"]}
    result = {"images": {}, "videos": {}, "audio": {}, "failed": {}, "script_changes": {}, "reused": [],
              "campaign_id": context["campaign"].id, "qa": {"pass": False}}
    jobs.start("admin", lambda progress: result, "preview", context).done.wait(10)
    at.run()
    assert "preview" not in at.session_state["media"] and jobs.get("admin") is None


def test_a_failure_to_save_the_draft_is_logged_from_the_background(logged_in, tmp_path, monkeypatch):
    from video_ads.generation import jobs
    from video_ads.ui import generation_tab

    _wav(tmp_path / "ref.wav")
    at = logged_in
    _generate(at, tmp_path, 1)
    fakes = Fakes(tmp_path)
    for name, provider in zip(("ImageProvider", "VideoProvider", "voice_provider"), fakes.all):
        monkeypatch.setattr(generation_tab, name, lambda provider=provider: provider)
    monkeypatch.setattr(generation_tab, "media_providers_configured",
                        lambda: {"image": True, "video": True, "tts": True})
    monkeypatch.setattr(generation_tab, "generate_media", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom-job")))

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(generation_tab, "save_draft", broken)
    _button(at, "Step 1: Generate voice-overs and images").click().run()
    assert any("boom-job" in e for e in _errors(at)) and jobs.get("admin") is None
    log = open(SETTINGS.audit_log_path, encoding="utf-8").read()
    assert "autosave_error" in log and "disk full" in log
