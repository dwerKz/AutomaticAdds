from video_ads.quality.scripts import script_qa
from video_ads.content.product_lock import build_product_lock, product_lock_prompt
from video_ads.content.repair import repair_prompt

def test_product_lock():
    lock=build_product_lock('Demo','','abc')
    assert lock['source_sha256']=='abc'
    assert 'exact product' in product_lock_prompt(lock).lower()

def test_repair_reasons():
    assert 'single continuous' in repair_prompt('FAIL_MULTI_SHOT').lower()

def test_tts_target():
    assert script_qa('Acesta este un text suficient de scurt pentru reclama noastra.',1.5)['speed']==1.5
