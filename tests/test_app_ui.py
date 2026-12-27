"""UI-level tests with Streamlit's AppTest: the whole flow through the real app.py."""
import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from streamlit.testing.v1 import AppTest

# Deterministic moving test pattern (see tests/test_v9_regressions.py): ffmpeg's `gradients` uses a random seed
# and keeps the motion clearly above the "frozen" threshold.
MOVING_1080 = ("color=c=gray:size=108x135:rate=30,geq=lum='128+40*sin(X/6+T*1.0)':cb=128:cr=128,"
               "scale=1080:1350:flags=neighbor,format=yuv420p")

APP = str(Path(__file__).resolve().parent.parent / "app.py")


def _wav(path, seconds=1):
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 8000 * seconds)
    return path


def _errors(at):
    return [e.value for e in at.error] + [str(x.value) for x in at.exception]


PAGES = ("product", "media", "ads", "export", "projects", "batch", "results")


def _go(at, page):
    at.session_state["page"] = page
    at.run()


def _button(at, label=None, key=None):
    """The button with that label or key, on the current page or on whichever page has it."""
    def find():
        return [b for b in at.button if (label is None or b.label == label) and (key is None or b.key == key)]

    for page in (None, *PAGES):
        if page:
            _go(at, page)
        if find():
            return find()[0]
    raise AssertionError(f"no button {label or key}")


def _chips(at, text):
    return [h for h in at.get("html") if f">{text}</span>" in h.proto.body]


@pytest.fixture()
def logged_in(monkeypatch):
    from video_ads.sources import product_page

    monkeypatch.setattr(product_page, "fetch_product", lambda url: {
        "url": url, "title": "Aspirator X", "description": "Aspirator compact pentru uz casnic."})
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not _errors(at)
    at.text_input[1].set_value("wrong")
    _button(at, "Sign in").click().run()
    assert any("parolă greșită" in e for e in _errors(at))
    at.text_input[1].set_value("test-pass")
    _button(at, "Sign in").click().run()
    assert at.session_state["logged_in"] and not _errors(at)
    return at


def _generate(at, wav_dir, n):
    buf = io.BytesIO()
    Image.new("RGB", (1000, 1000), (255, 255, 255)).save(buf, "JPEG")
    at.text_input[0].set_value("https://example.com/p")
    at.file_uploader[0].upload("prod.jpg", buf.getvalue(), "image/jpeg")
    at.file_uploader[1].upload("voice.wav", (Path(wav_dir) / "ref.wav").read_bytes(), "audio/wav")
    at.number_input[0].set_value(n)
    at.run()
    _button(at, "Generate package").click().run()
    assert not _errors(at), _errors(at)
    return at.session_state["package"]


def test_generate_regenerate_and_approve_through_ui(logged_in, tmp_path):
    _wav(tmp_path / "ref.wav")
    at = logged_in
    pkg = _generate(at, tmp_path, 6)  # a larger campaign passes validation
    assert [len(pkg[k]) for k in ("hooks", "body_pool", "tts_scripts")] == [6, 12, 6]
    camp_id = at.session_state["campaign"].id

    before = at.session_state["package"]["body_pool"][3]["video_prompt"]
    _button(at, "Alternative frame", key="b3").click().run()
    assert at.session_state["package"]["body_pool"][3]["video_prompt"] != before and not _errors(at)

    camp = at.session_state["campaign"]
    assert camp.id != camp_id  # package content changed -> new campaign id -> approvals start clean
    for ad in camp.ads:
        _button(at, key="ap" + ad.id).click().run()
    at.run()  # approvals survive reruns
    approved = _chips(at, "Approved")
    assert len(approved) == len(camp.ads) and not _errors(at)


def test_export_through_ui(logged_in, tmp_path_factory):
    """generate -> (fake) media -> assemble -> approve -> export; checks the zip the user would download."""
    import subprocess

    from video_ads.generation.orchestrator import generate_media
    from video_ads.media.probe import ffmpeg_exe

    d = Path(tmp_path_factory.mktemp("ui"))
    _wav(d / "ref.wav")
    ff = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error"]
    subprocess.run(ff + ["-f", "lavfi", "-i", MOVING_1080, "-t", "5", "-c:v", "libx264",
                         "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(d / "clip.mp4")], check=True)
    subprocess.run(ff + ["-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000", "-t", "16", str(d / "v.mp3")], check=True)
    clip, voice = (d / "clip.mp4").read_bytes(), (d / "v.mp3").read_bytes()

    class Nano:
        model = "fake"

        def generate_image(self, *a, **k):
            b = io.BytesIO()
            Image.new("RGB", (900, 900), (30, 120, 200)).save(b, "PNG")
            return {"base64": base64.b64encode(b.getvalue()).decode()}

    class Omni:
        model = "fake"

        def generate_video(self, *a, **k):
            return {"base64": base64.b64encode(clip).decode()}

    class TTS:
        model = "fake"

        def generate_voice(self, *a, **k):
            return {"base64": base64.b64encode(voice).decode()}

    at = logged_in
    _generate(at, d, 1)
    ss = at.session_state
    ss["media"]["generated"] = generate_media(ss["package"], ss["product"], ss["media"]["product_image"],
                                              ss["media"]["voice_reference"], ss["campaign"], Nano(), Omni(), TTS())
    at.run()
    _button(at, "Assemble ads").click().run()
    assert len(at.session_state["final_videos"]) == 1 and not _errors(at), _errors(at)

    _button(at, "Build archive").click().run()  # blocked until the ad is approved
    assert any("aprobate" in e for e in _errors(at)) and not at.session_state["export_zip"]
    _button(at, key="apAD_01").click().run()
    _button(at, "Build archive").click().run()
    assert at.session_state["export_zip"] and not _errors(at), _errors(at)
    assert len(at.get("download_button")) == 1  # visible after the rerun (it vanished inside `if st.button`)

    z = zipfile.ZipFile(io.BytesIO(at.session_state["export_zip"]))
    names = z.namelist()
    assert len(names) == len(set(names)) and names.count("manifest.json") == 1
    man = json.loads(z.read("manifest.json"))
    assert man["approved"] and man["qa_pass"] and man["exported_by"] == "admin"
    assert man["generation_policy"]["strict_visual_qa"] is False
    assert man["asset_registry"] and all(r["path"] in names for r in man["asset_registry"].values())
    for row in json.loads(z.read("integrity.json"))["files"]:
        assert hashlib.sha256(z.read(row["path"])).hexdigest() == row["sha256"]
    assert any(n.endswith(".srt") for n in names)


def test_save_project_with_uploaded_body_videos(logged_in, tmp_path):
    """A project with uploaded body videos (a list) can be saved."""
    at = logged_in
    _wav(tmp_path / "ref.wav")
    _generate(at, tmp_path, 1)
    at.session_state["media"]["body_videos"] = [{"name": "a.mp4", "data": b"123"}]
    at.run()
    _button(at, "Save current version").click().run()
    assert not at.exception and any("Versiune salvată" in s.value for s in at.success)
    summary = json.loads(__import__("video_ads.storage.database", fromlist=["load_projects"]).load_projects("admin")[0][2])["media"]
    assert any(row["key"] == "body_videos[0]" for row in summary)

    at.session_state["package"] = None  # no package: friendly warning instead of silently doing nothing
    at.run()
    _button(at, "Save current version").click().run()
    assert any("There is no plan" in w.value for w in at.warning)


def test_review_remix_approve_export_and_reload_through_ui(logged_in, tmp_path_factory, monkeypatch):
    """The whole review flow, in the order a user presses the buttons."""
    from test_workflow import Fakes, _ff

    from video_ads.ui import generation_tab

    d = Path(tmp_path_factory.mktemp("flow"))
    _wav(d / "ref.wav")
    _ff("-f", "lavfi", "-i", MOVING_1080, "-t", "5", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(d / "c.mp4"))
    _ff("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000", "-t", "16", str(d / "good.wav"))
    fakes = Fakes(d)
    images, videos, voices = fakes.all
    monkeypatch.setattr(generation_tab, "ImageProvider", lambda: images)
    monkeypatch.setattr(generation_tab, "VideoProvider", lambda: videos)
    monkeypatch.setattr(generation_tab, "voice_provider", lambda: voices)
    monkeypatch.setattr(generation_tab, "media_providers_configured",
                        lambda: {"image": True, "video": True, "tts": True})
    step1, step2 = "Step 1: Generate voice-overs and images", "Step 2: Generate videos"

    at = logged_in
    package = _generate(at, d, 2)
    _go(at, "media")
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Images to generate"] == "6" and metrics["Videos to generate"] == "6"
    assert _button(at, step2).proto.disabled
    _button(at, step1).click().run()
    assert not _errors(at) and fakes.calls["vid"] == 0 and not _button(at, step2).proto.disabled

    _button(at, key="redo_HOOK_01").click().run()
    assert _button(at, step2).proto.disabled
    fakes.calls.update(img=0)
    _button(at, step1).click().run()
    assert fakes.calls["img"] == 1

    _button(at, step2).click().run()
    assert not _errors(at) and fakes.calls["vid"] == 6
    ads = at.session_state["campaign"].ads
    assert _button(at, key="apAD_01").proto.disabled  # nothing final to look at yet

    _button(at, "Assemble ads").click().run()
    assert not _errors(at), _errors(at)
    for ad in ads:
        _button(at, key="ap" + ad.id).click().run()
    _button(at, "Build archive").click().run()
    assert at.session_state["export_zip"], _errors(at)

    pairs = [a.body_ids for a in at.session_state["campaign"].ads]
    _go(at, "ads")
    remix = [n for n in at.number_input if n.label.startswith("Remix variation")][0]
    remix.set_value(1).run()
    assert not at.session_state["final_videos"] and not at.session_state["export_zip"]
    assert [a.body_ids for a in at.session_state["campaign"].ads] != pairs

    _button(at, "Save current version").click().run()
    at.session_state["package"] = None
    at.session_state["media"] = {}
    at.run()
    [b for b in at.button if (b.key or "").startswith("load_")][0].click().run()
    assert not _errors(at), _errors(at)
    assert at.session_state["package"]["hooks"] == package["hooks"]
    assert {"product_image", "voice_reference"} <= set(at.session_state["media"])
    fakes.calls.update(img=0, vid=0, tts=0)
    _button(at, step1).click().run()
    _button(at, step2).click().run()
    assert fakes.calls == {"img": 0, "vid": 0, "tts": 0} and not _errors(at)


def test_regenerating_an_item_drops_the_stale_preview(logged_in, tmp_path):
    _wav(tmp_path / "ref.wav")
    at = logged_in
    _generate(at, tmp_path, 2)
    at.session_state["media"]["preview"] = {"images": {}, "campaign_id": at.session_state["campaign"].id}
    at.run()
    _button(at, "Alternative frame", key="b1").click().run()
    assert "preview" not in at.session_state["media"] and not _errors(at)
