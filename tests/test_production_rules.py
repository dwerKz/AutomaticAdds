from video_ads.quality.diversity import diversity_qa, body_distribution_qa
from video_ads.retry import idempotency_key
from video_ads.files import safe_filename
from video_ads.generation.run_state import RunStateStore

def test_idempotency_stable():
    assert idempotency_key('a','b') == idempotency_key('a','b')
    assert idempotency_key('a','b') != idempotency_key('a','c')

def test_safe_filename_blocks_paths():
    assert '/' not in safe_filename('../../secret.txt')
    assert safe_filename('ok.mp4') == 'ok.mp4'

def test_diversity_flags_duplicates():
    x={'id':'1','image_prompt':'woman in kitchen using product, vertical 4:5','video_prompt':'one simple action'}
    y={'id':'2','image_prompt':'woman in kitchen using product, vertical 4:5','video_prompt':'one simple action'}
    assert not diversity_qa([x,y])['pass']

def test_body_distribution():
    bodies=[{'image_prompt':'senior in kitchen indoors'}, {'image_prompt':'child in park outdoors'}, {'image_prompt':'middle-aged adult in forest nature'}, {'image_prompt':'family of 4 in garden'}]
    assert body_distribution_qa(bodies)['pass']

def test_state_store(tmp_path):
    s=RunStateStore(tmp_path/'state.json'); s.set('r','c','INPUT'); assert s.resume_state('r')=='INPUT'
