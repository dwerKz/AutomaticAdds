"""Core behaviour: campaign, providers, assembly, storage and export."""
import base64
import importlib
import io
import json
import pkgutil
import py_compile
import subprocess
import threading
import zipfile
from pathlib import Path

import pytest
from PIL import Image

import video_ads

# Deterministic moving test pattern (a sine wave sliding sideways, rendered small and scaled up). Unlike ffmpeg's
# `gradients`/`testsrc2` it is byte-identical on every run and its frame-to-frame motion (~21) sits far from both
# QA thresholds (frozen < 0.8, scene cut > 55), so the tests cannot flake on the visual heuristics.
MOVING_1080 = ("color=c=gray:size=108x135:rate=30,geq=lum='128+40*sin(X/6+T*1.0)':cb=128:cr=128,"
               "scale=1080:1350:flags=neighbor,format=yuv420p")
MOVING_720 = ("color=c=gray:size=72x128:rate=24,geq=lum='128+40*sin(X/5+T*1.0)':cb=128:cr=128,"
              "scale=720:1280:flags=neighbor,format=yuv420p")

ROOT = Path(__file__).resolve().parent.parent


# fixtures: tiny synthetic media made with the bundled ffmpeg (no network, no paid API)
@pytest.fixture(scope="session")
def media(tmp_path_factory):
    from video_ads.media.probe import ffmpeg_exe

    d = tmp_path_factory.mktemp("media")
    ff = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error"]

    def run(*args):
        subprocess.run(ff + list(args), check=True)

    run("-f", "lavfi", "-i", MOVING_1080, "-t", "5", "-c:v", "libx264",
        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(d / "clip.mp4"))
    run("-f", "lavfi", "-i", MOVING_720, "-t", "5", "-c:v", "libx264",
        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(d / "clip_916.mp4"))
    run("-f", "lavfi", "-i", "color=c=0x2060a0:size=1080x1350:rate=30", "-t", "5", "-c:v", "libx264",
        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(d / "static.mp4"))
    run("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000", "-t", "16", str(d / "voice16.mp3"))
    run("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000", "-t", "4", str(d / "voice4.mp3"))
    run("-f", "lavfi", "-i", "sine=frequency=200:sample_rate=44100", "-t", "3", str(d / "bgm.mp3"))
    run("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000", "-t", "2", str(d / "ref.wav"))
    Image.new("RGB", (900, 900), (240, 240, 240)).save(d / "product.jpg", "JPEG")
    return d


# 1. the project must at least compile and import
@pytest.mark.parametrize("path", sorted([ROOT / "app.py", *ROOT.glob("video_ads/**/*.py")]), ids=lambda p: p.name)
def test_every_module_compiles(path):
    """Every module compiles."""
    py_compile.compile(str(path), doraise=True)


def test_core_modules_import():
    for module in pkgutil.walk_packages(video_ads.__path__, "video_ads."):
        importlib.import_module(module.name)


# 2. deterministic fallback must satisfy its own validation for every N offered by the UI
PROFILES = [
    {"title": "Aspirator X", "description": "Aspirator compact pentru uz casnic, cu filtru lavabil."},
    {"title": "Aspirator robot Xiaomi Mi Robot Vacuum S10 Plus - Navigare laser, putere 4000 Pa | Magazin",
     "description": "Aspirator robot cu navigare laser LDS si putere de aspirare de 4000 Pa, control din aplicatie."},
    {"title": "", "description": ""},
]


@pytest.mark.parametrize("n", range(1, 21))
@pytest.mark.parametrize("product", PROFILES, ids=["short", "long", "empty"])
def test_fallback_is_valid_for_every_n(n, product):
    """The template package is valid for every N."""
    from video_ads.content.claims import package_claims_qa
    from video_ads.quality.scripts import script_qa
    from video_ads.content.rules import body_count, validate_package
    from video_ads.content.fallback_templates import build_fallback_package
    from video_ads.quality.package import package_qa

    p = build_fallback_package(product, [], n)
    validate_package(p, n)
    qa = package_qa(p, n, body_count(n))
    assert qa["status"] == "PASS", qa["issues"]
    assert package_claims_qa(p, product)["pass"]
    assert all(script_qa(s["script"])["pass"] for s in p["tts_scripts"])
    assert len({s["script"] for s in p["tts_scripts"]}) == n


def test_regenerate_item_changes_item_and_keeps_package_valid():
    """Regenerating gives a different item that keeps its role."""
    from video_ads.content.fallback_templates import build_fallback_package
    from video_ads.content.generator import regenerate_item
    from video_ads.content.rules import validate_package

    prod = PROFILES[0]
    pk = build_fallback_package(prod, [], 3)
    for kind, key in (("hook", "hooks"), ("body", "body_pool"), ("tts", "tts_scripts")):
        for idx in range(len(pk[key])):
            old = pk[key][idx]
            new = regenerate_item(prod, kind, idx, 3, variant=idx, current_package=pk)
            field = "script" if kind == "tts" else "video_prompt"
            assert new["id"] == old["id"] and new[field] != old[field]
            pk[key][idx] = new
    validate_package(pk, 3)


def test_openai_failure_falls_back_with_visible_warning(monkeypatch):
    from video_ads.content import generator

    monkeypatch.setattr(generator.SETTINGS, "openai_api_key", "sk-test")
    monkeypatch.setattr(generator, "_request_openai_package", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("401")))
    pkg = generator.generate_package(PROFILES[0], [], 3)
    assert pkg["source"].startswith("deterministic fallback")
    assert pkg["warnings"]
    generator.validate_package(pkg, 3)


def test_openai_request_has_no_temperature(monkeypatch):
    """GPT-5 family models reject temperature != default with HTTP 400."""
    from video_ads.content import generator

    seen = {}

    class FakeCompletions:
        def create(self, **kw):
            seen.update(kw)
            raise RuntimeError("stop here")

    class FakeClient:
        def __init__(self, **kw):
            self.chat = type("C", (), {"completions": FakeCompletions()})()

    monkeypatch.setattr(generator, "OpenAI", FakeClient)
    monkeypatch.setattr(generator.SETTINGS, "openai_api_key", "sk-test")
    with pytest.raises(RuntimeError):
        generator._request_openai_package(PROFILES[0], [], 2)
    assert "temperature" not in seen


# 3. media probing / QA without ffprobe
def test_probe_works_with_and_without_ffprobe(media):
    """Probing works with the bundled ffmpeg alone."""
    from video_ads.media import probe as mp

    for use_ffprobe in (True, False):
        v = mp.probe_media(media / "clip.mp4", use_ffprobe=use_ffprobe)
        assert (v["width"], v["height"]) == (1080, 1350) and abs(v["duration"] - 5.0) < 0.1 and v["has_video"]
        a = mp.probe_media(media / "voice16.mp3", use_ffprobe=use_ffprobe)
        assert abs(a["duration"] - 16.0) < 0.2 and a["has_audio"] and not a["has_video"]
        with pytest.raises(FileNotFoundError):
            mp.probe_media(media / "nope.mp4", use_ffprobe=use_ffprobe)


def test_video_and_audio_qa(media):
    from video_ads.quality.audio import voice_audio_qa
    from video_ads.quality.technical import video_qa

    assert video_qa(str(media / "clip.mp4"), 5.0)["pass"]
    assert not video_qa(str(media / "clip.mp4"), 5.0, require_audio=True)["pass"]
    assert not video_qa(str(media / "nope.mp4"))["pass"]
    assert not voice_audio_qa(str(media / "voice16.mp3"), target_seconds=10.0, final_speed=1.5)["pass"]  # would be cut
    assert voice_audio_qa(str(media / "voice16.mp3"), target_seconds=10.7, final_speed=1.5)["pass"]
    assert not voice_audio_qa(str(media / "voice4.mp3"), target_seconds=10.0, final_speed=1.5)["pass"]


def test_visual_heuristic_detects_frozen_video(media):
    from video_ads.quality.visual import heuristic_visual_qa, visual_contract

    assert heuristic_visual_qa(str(media / "clip.mp4"))["pass"]
    frozen = heuristic_visual_qa(str(media / "static.mp4"))
    assert not frozen["pass"] and "frozen" in " ".join(frozen["issues"])
    assert not visual_contract(str(media / "static.mp4"))["pass"]


def test_merge_video(media, tmp_path):
    from video_ads.quality.technical import video_qa
    from video_ads.media.assembly import assemble_ad

    hook, bodies = str(media / "clip.mp4"), [str(media / "clip_916.mp4"), str(media / "clip.mp4")]
    # 16 s at 1.5x is 10.67 s: too long for a 10 s ad, its ending must not be cut off
    ok, msg = assemble_ad(hook, bodies, str(media / "voice16.mp3"), str(tmp_path / "long.mp4"))
    assert not ok and "longer" in msg
    # mixed resolutions/fps, a voice that ends with the picture
    out = tmp_path / "a.mp4"
    ok, msg = assemble_ad(hook, bodies, str(media / "voice16.mp3"), str(out), audio_speed=1.6)
    assert ok, msg
    q = video_qa(str(out), 10.0, 0.4, require_audio=True)
    assert q["pass"], q
    # with looping background music
    ok, msg = assemble_ad(hook, bodies, str(media / "voice16.mp3"), str(tmp_path / "b.mp4"),
                             bgm_path=str(media / "bgm.mp3"), audio_speed=1.6)
    assert ok, msg
    # a TTS that is too short after the speed-up is rejected instead of silently shortening the video
    ok, msg = assemble_ad(hook, bodies, str(media / "voice4.mp3"), str(tmp_path / "c.mp4"))
    assert not ok and "too short" in msg.lower()
    ok, msg = assemble_ad(str(media / "nope.mp4"), [], str(media / "voice16.mp3"), str(tmp_path / "d.mp4"))
    assert not ok and "not found" in msg.lower()


def test_speed_settings_are_consistent(monkeypatch):
    """Provider 1.0x + final 1.5x -> 1.5x at assembly; provider already 1.5x -> 1.0x (never applied twice)."""
    from video_ads.config import Settings

    assert Settings(tts_generation_speed=1.0, speed=1.5).assembly_audio_speed == pytest.approx(1.5)
    assert Settings(tts_generation_speed=1.5, speed=1.5).assembly_audio_speed == pytest.approx(1.0)


def test_atempo_chain_stays_in_supported_range():
    from video_ads.media.assembly import _atempo_chain

    assert _atempo_chain(1.0) == "anull"
    assert _atempo_chain(1.5) == "atempo=1.5"
    assert _atempo_chain(3.0) == "atempo=2,atempo=1.5"


# 4. data layer
def test_db_connections_are_closed_and_schema_is_lazy():
    import sqlite3

    from video_ads.storage.database import authenticate, db, init_db

    with db() as c:
        c.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):  # closed connection
        c.execute("SELECT 1")
    init_db()
    assert authenticate("admin", "test-pass") and not authenticate("admin", "bad")


def test_update_job_keeps_previous_result():
    from video_ads.storage.database import create_job, get_job, update_job

    jid = create_job("u", "k", {"a": 1})
    update_job(jid, "running", result={"name": "batches/1"})
    update_job(jid, "succeeded")  # no result given: must NOT overwrite with 'null'
    assert json.loads(get_job(jid)[5]) == {"name": "batches/1"}


def test_approvals_are_scoped_per_campaign():
    """Approvals are scoped to their campaign."""
    from video_ads.storage.approvals import ApprovalStore

    ApprovalStore(scope="camp_A").set("AD_01", "approved", "u")
    assert ApprovalStore(scope="camp_A").get("AD_01")["status"] == "approved"
    assert ApprovalStore(scope="camp_B").get("AD_01")["status"] == "draft"
    assert ApprovalStore(scope="camp_A").all_approved(["AD_01"])
    assert not ApprovalStore(scope="camp_B").all_approved(["AD_01"])


def test_campaign_id_is_stable_for_same_content_and_changes_with_it():
    """The campaign id is stable."""
    from video_ads.content.fallback_templates import build_fallback_package
    from video_ads.domain.campaign import make_campaign

    p = build_fallback_package(PROFILES[0], [], 3)
    assert make_campaign(p, {}).id == make_campaign(p, {}).id
    p2 = build_fallback_package(PROFILES[0], [], 3)
    p2["hooks"][0]["video_prompt"] += " changed"
    assert make_campaign(p, {}).id != make_campaign(p2, {}).id


def test_asset_registry_is_thread_safe(tmp_path):
    from video_ads.storage.asset_registry import AssetRegistry

    reg = AssetRegistry(tmp_path / "reg")
    errors = []

    def work(i):
        try:
            for j in range(15):
                reg.register(asset_id=f"A{i}_{j}", kind="image", data=bytes([i, j]) * 10, meta={"extension": "jpg"})
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(reg.data) == 120
    assert len(json.loads((tmp_path / "reg" / "asset_registry.json").read_text())) == 120


def test_safe_filename_never_returns_dotdot():
    from video_ads.files import safe_filename

    assert safe_filename("..") == "file" and safe_filename("") == "file"
    assert "/" not in safe_filename("../../etc/passwd") and safe_filename("../../etc/passwd") == "passwd"


def test_audit_log_survives_reserved_keys(tmp_path):
    from video_ads.storage.audit_log import log_event

    p = tmp_path / "a.log"
    log_event(p, "real_event", event="shadow", ts="x", user="u")
    row = json.loads(p.read_text().splitlines()[0])
    assert row["event"] == "real_event" and isinstance(row["ts"], float)


def test_config_accepts_names_from_env_example(monkeypatch):
    from video_ads.config import Settings

    monkeypatch.setenv("PIPELINE_DB", "x/y.db")
    monkeypatch.setenv("GEMINI_IMAGE_MODEL", "img-model")
    monkeypatch.setenv("GEMINI_VIDEO_MODEL", "vid-model")
    s = Settings(_env_file=None)
    assert (s.db_path, s.image_model, s.video_model) == ("x/y.db", "img-model", "vid-model")


# 5. claims guard
def test_claims_guard_detects_100_percent_and_normalises_numbers():
    from video_ads.content.claims import validate_claims

    product = {"title": "X", "description": "Reduce timpul cu 50% si are 2,5 litri."}
    assert any("100%" in i for i in validate_claims("Garantat 100%.", product)["issues"])  # '%' before punctuation
    assert validate_claims("Reduce timpul cu 50 % si are 2.5 litri", product)["pass"]
    assert not validate_claims("Economisesti 70% din timp.", product)["pass"]


# 6. provider clients
class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._p, self.text, self.ok = status, payload or {}, text, status < 400
        self.content = b""

    def json(self):
        return self._p


def test_gemini_key_goes_in_header_never_in_url(monkeypatch):
    """The API key never appears in URLs or error messages."""
    from video_ads.providers import gemini as gc

    seen = {}

    def fake_request(method, url, **kw):
        seen.update(method=method, url=url, **kw)
        return _Resp(200, {"id": "i1"})

    monkeypatch.setattr(gc.requests, "request", fake_request)
    gc._post_interaction("SECRET-KEY", {"model": "m"})
    assert "SECRET-KEY" not in seen["url"] and "key" not in (seen.get("params") or {})
    assert seen["headers"]["x-goog-api-key"] == "SECRET-KEY"


def test_gemini_error_carries_status_and_redacts_key(monkeypatch):
    from video_ads.providers import gemini as gc
    from video_ads.retry import classify_http_error

    monkeypatch.setattr(gc.requests, "request", lambda *a, **k: _Resp(429, text="quota for SECRET-KEY"))
    with pytest.raises(gc.GeminiError) as ei:
        gc._post_interaction("SECRET-KEY", {})
    assert ei.value.status_code == 429 and "SECRET-KEY" not in str(ei.value)
    assert classify_http_error(ei.value) == "retry"


def test_retry_call_retries_transient_then_succeeds():
    from video_ads.retry import retry_call

    class Busy(Exception):
        status_code = 503

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise Busy()
        return "ok"

    assert retry_call(flaky, attempts=3, base_delay=0) == "ok" and calls["n"] == 3
    with pytest.raises(ValueError):
        retry_call(lambda: (_ for _ in ()).throw(ValueError("x")), attempts=3, base_delay=0)


def test_gemini_batch_uses_documented_request_format(monkeypatch):
    """Batch requests use the documented Gemini format."""
    from video_ads.providers import gemini_batch as bj

    seen = {}

    def fake_request(method, url, key, **kw):
        seen.update(method=method, url=url, json=kw.get("json"), headers=kw.get("headers"))
        return _Resp(200, {"name": "batches/123"})

    monkeypatch.setattr(bj, "_request", fake_request)
    reqs = [bj.make_inline_request("HOOK_01", "a prompt")]
    res = bj.GeminiBatchClient("K", "gemini-3-pro-image").create_inline(reqs)
    assert res["name"] == "batches/123"
    assert seen["url"].endswith("/models/gemini-3-pro-image:batchGenerateContent")
    entry = seen["json"]["batch"]["input_config"]["requests"]["requests"][0]
    assert entry["metadata"]["key"] == "HOOK_01"
    assert entry["request"]["contents"][0]["parts"][0]["text"] == "a prompt"


def test_json_client_fails_fast_on_client_errors(monkeypatch):
    from video_ads.providers import http as http_client

    calls = {"n": 0}

    class FakeSession:
        def post(self, *a, **k):
            calls["n"] += 1
            return _Resp(401, text="bad key SECRET")

    monkeypatch.setenv("T_URL", "http://x")
    monkeypatch.setenv("T_KEY", "SECRET")
    c = http_client.HttpJsonClient("T_URL", "T_KEY")
    c.session = FakeSession()
    with pytest.raises(http_client.ProviderError) as ei:
        c.generate_with_retry({}, attempts=3)
    assert calls["n"] == 1 and "SECRET" not in str(ei.value)  # 401 is not retried 3x (and paid 3x)


# 7. scraping
def test_scrape_handles_missing_content_and_utf8(monkeypatch):
    from video_ads.sources import product_page

    html = ('<html><head><meta charset="utf-8"><meta property="og:title">'
            '<title>Mașină de tuns</title><meta name="description" content="Description cu diacritice: ăîșț"></head></html>'
            ).encode("utf-8")
    monkeypatch.setattr(product_page, "_fetch_page", lambda url: (html, url))
    data = product_page.fetch_product("https://example.com/p")  # og:title without content
    assert data["title"] == "Mașină de tuns" and "ăîșț" in data["description"]


@pytest.mark.parametrize("bad", ["ftp://example.com", "file:///etc/passwd", "http://127.0.0.1/admin",
                                 "http://169.254.169.254/latest/meta-data", "http://localhost:8501", "javascript:alert(1)"])
def test_url_validation_blocks_non_public_targets(bad):
    from video_ads.sources.product_page import validate_public_url

    with pytest.raises(ValueError):
        validate_public_url(bad)


def test_normalize_image_handles_transparency_and_exif():
    from video_ads.media.images import normalize_image_bytes

    rgba = Image.new("RGBA", (600, 600), (0, 0, 0, 0))
    b = io.BytesIO()
    rgba.save(b, "PNG")
    out = Image.open(io.BytesIO(normalize_image_bytes(b.getvalue())))
    assert out.size == (1080, 1350)
    assert out.getpixel((540, 675))[0] > 240  # transparent -> white, not black


# 8. orchestrator end to end with fake providers (+ resume, subtitles, speeds, zip integrity)
class _FakeProviders:
    def __init__(self, media):
        self.calls = {"img": 0, "vid": 0, "tts": 0}
        clip = (media / "clip.mp4").read_bytes()
        voice = (media / "voice16.mp3").read_bytes()
        outer = self

        class Nano:
            model = "fake-img"

            def generate_image(self, prompt, path):
                outer.calls["img"] += 1
                b = io.BytesIO()
                Image.new("RGB", (900, 900), (30, 120, 200)).save(b, "PNG")
                return {"base64": base64.b64encode(b.getvalue()).decode()}

        class Omni:
            model = "fake-vid"

            def generate_video(self, *a, **k):
                outer.calls["vid"] += 1
                return {"base64": base64.b64encode(clip).decode()}

        class TTS:
            model = "fake-tts"

            def generate_voice(self, *a, **k):
                outer.calls["tts"] += 1
                return {"base64": base64.b64encode(voice).decode()}

        self.nano, self.omni, self.tts = Nano(), Omni(), TTS()


def test_orchestrator_end_to_end_resume_and_export(media, tmp_path):
    from video_ads.export.archive import verify_zip, write_integrity
    from video_ads.generation.assembly import assemble_generated_ads
    from video_ads.generation.orchestrator import generate_media
    from video_ads.content.fallback_templates import build_fallback_package
    from video_ads.export.manifest import write_manifest
    from video_ads.domain.campaign import make_campaign
    from video_ads.export.archive import build_campaign_zip

    prod = PROFILES[0]
    pk = build_fallback_package(prod, [], 2)
    camp = make_campaign(pk, prod)
    fp = _FakeProviders(media)
    pimg = {"name": "../../prod.jpg", "data": (media / "product.jpg").read_bytes()}  # hostile file name
    vref = {"name": "ref.wav", "data": (media / "ref.wav").read_bytes()}

    # a full run records every asset
    g = generate_media(pk, prod, pimg, vref, camp, fp.nano, fp.omni, fp.tts)
    assert g["qa"]["pass"] and g["campaign_id"] == camp.id
    assert (len(g["images"]), len(g["videos"]), len(g["audio"])) == (6, 6, 2)
    assert fp.calls == {"img": 6, "vid": 6, "tts": 2}
    assert len(g["registry"]) == 14  # image + video registered under different ids (they overwrote each other)

    masters = assemble_generated_ads(g, camp)  # default speeds: TTS must be sped up 1.5x
    assert set(masters) == {"AD_01", "AD_02"}
    for m in masters.values():
        assert m["qa"]["pass"] and abs(m["qa"]["duration"] - 10.0) < 0.4 and m["qa"]["audio"]
        assert m["srt_data"].decode().strip().startswith("1\n")  # subtitles were never produced before

    # resume: same inputs -> nothing is generated (or paid) again
    fp.calls.update(img=0, vid=0, tts=0)
    g2 = generate_media(pk, prod, pimg, vref, camp, fp.nano, fp.omni, fp.tts)
    assert fp.calls == {"img": 0, "vid": 0, "tts": 0} and len(g2["reused"]) == 14

    # export tree -> zip with ONE manifest that matches integrity.json
    root = tmp_path / "campaign"
    (root / "ads").mkdir(parents=True)
    for m in masters.values():
        (root / "ads" / m["name"]).write_bytes(m["data"])
    write_manifest(root, camp, pk, None, extra={"approved": True})
    write_integrity(root)
    out = tmp_path / "x.zip"
    build_campaign_zip(root, {"schema_version": "x"}, out)
    names = zipfile.ZipFile(out).namelist()
    assert names.count("manifest.json") == 1
    assert verify_zip(out)["pass"]


def test_failed_generation_is_recorded_and_stops_early(media):
    from video_ads.generation.orchestrator import generate_media
    from video_ads.content.fallback_templates import build_fallback_package
    from video_ads.domain.campaign import make_campaign
    from video_ads.generation.run_state import RunStateStore

    prod = PROFILES[0]
    pk = build_fallback_package(prod, [], 2)
    camp = make_campaign(pk, prod)
    fp = _FakeProviders(media)

    class BadNano:
        model = "bad"

        def generate_image(self, *a, **k):
            raise ValueError("boom")

    with pytest.raises(ValueError):
        generate_media(pk, prod, {"name": "p.jpg", "data": (media / "product.jpg").read_bytes()},
                       {"name": "r.wav", "data": (media / "ref.wav").read_bytes()}, camp, BadNano(), fp.omni, fp.tts)
    assert fp.calls["vid"] == 0 and fp.calls["tts"] == 0
    from video_ads.storage.database import db

    with db() as c:
        row = c.execute("SELECT state,error FROM pipeline_runs WHERE campaign_id=? ORDER BY updated_at DESC",
                        (camp.id,)).fetchone()
    assert row[0] == "FAILED" and "boom" in row[1]
    assert RunStateStore().get("does-not-exist") is None


def test_decode_output_variants():
    from video_ads.generation.orchestrator import audio_extension, decode_output

    raw = b"hello world" * 10
    b64 = base64.b64encode(raw).decode()
    wrapped = "\n".join(b64[i:i + 20] for i in range(0, len(b64), 20))  # newlines made validate=True fail
    assert decode_output(b64) == raw and decode_output(wrapped) == raw and decode_output("data:x/y;base64," + b64) == raw
    with pytest.raises(ValueError):
        decode_output("this is not base64!!")
    assert audio_extension(b"RIFFxxxxWAVE") == ".wav" and audio_extension(b"ID3....") == ".mp3"


def test_zip_contains_single_manifest_even_if_root_has_one(tmp_path):
    from video_ads.export.archive import build_campaign_zip

    root = tmp_path / "r"
    root.mkdir()
    (root / "manifest.json").write_text('{"full": true}')
    out = tmp_path / "o.zip"
    build_campaign_zip(root, {"small": True}, out)
    z = zipfile.ZipFile(out)
    assert z.namelist().count("manifest.json") == 1 and json.loads(z.read("manifest.json")) == {"full": True}
