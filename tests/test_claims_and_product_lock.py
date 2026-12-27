import io
from PIL import Image

from video_ads.content.claims import validate_claims, package_claims_qa
from video_ads.content.fallback_templates import build_fallback_package
from video_ads.content.rules import validate_package
from video_ads.content.product_lock import build_product_lock
from video_ads.content.repair import generation_instruction
from video_ads.content.repair import diagnose_video_qa
from video_ads.media.images import normalize_image_bytes


def test_claims_guard_blocks_unsupported_number():
    product={"title":"Demo","description":"Description simpla fara procente."}
    q=validate_claims("Economisesti 50% din timp.",product)
    assert not q["pass"]
    assert "50%" in q["issues"][0]


def test_claims_guard_allows_sourced_number():
    product={"title":"Demo","description":"Reduce timpul cu 50% conform descrierii produsului."}
    assert validate_claims("Poate reduce timpul cu 50%.",product)["pass"]


def test_product_lock_is_injected():
    lock=build_product_lock("Demo","https://example.test","abc")
    prompt=generation_instruction("Use the product once.",lock)
    assert "PRODUCT LOCK" in prompt
    assert "Use the product once." in prompt


def test_image_normalization_exact_dimensions():
    im=Image.new("RGB",(1600,900),(255,255,255)); raw=io.BytesIO(); im.save(raw,format="JPEG")
    out=normalize_image_bytes(raw.getvalue())
    im2=Image.open(io.BytesIO(out))
    assert im2.size==(1080,1350)


def test_repair_diagnosis_separates_resolution_and_duration():
    technical={"pass":False,"duration":4.0,"expected_duration":5.0,"width":720,"height":1280}
    reasons=diagnose_video_qa(technical,{"heuristic":{"issues":[]},"semantic":{"available":False}})
    assert "FAIL_DURATION" in reasons
    assert "FAIL_RESOLUTION" in reasons


def test_fallback_still_validates_v73_contract():
    product={"title":"Demo","description":"produs util pentru uz zilnic"}
    p=build_fallback_package(product,[],4)
    validate_package(p,4)
    assert package_claims_qa(p,product)["pass"]
