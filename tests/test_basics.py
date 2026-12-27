import sys
sys.path.insert(0, ".")
from video_ads.quality.package import prompt_qa
from video_ads.generation.budget import Budget
from video_ads.media.subtitles import make_srt

def test_prompt_contract():
    q=prompt_qa("English product prompt, 1080x1350, 4:5, 5 seconds", ["1080x1350","4:5","5 seconds"])
    assert q["pass"]

def test_budget():
    b=Budget(limit=10, image_unit=1, video_unit=2, tts_unit=.5)
    assert b.can_run(7)
    b.charge(7)
    assert not b.can_run(4)

def test_srt(tmp_path):
    p=make_srt("un doi trei patru cinci sase sapte", out_path=str(tmp_path/"a.srt"))
    assert p

def test_body_pool_backward_compatibility():
    from video_ads.content.fallback_templates import build_fallback_package
    from video_ads.content.rules import body_count, validate_package
    p = build_fallback_package({"title":"Demo","description":"useful product"}, [], 4)
    assert len(p["body_pool"]) == body_count(4)
    assert p["bodies"] is p["body_pool"]
    validate_package(p, 4)

def test_campaign_orchestration():
    from video_ads.content.fallback_templates import build_fallback_package
    from video_ads.domain.campaign import make_campaign
    p = build_fallback_package({"title":"Demo","description":"useful product"}, [], 4)
    c = make_campaign(p, {"title":"Demo"})
    assert len(c.ads) == 4
    assert all(len(a.body_ids) >= 2 for a in c.ads)
    assert all(a.tts_id for a in c.ads)
