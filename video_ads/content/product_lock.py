"""Product identity lock added to every media prompt."""
from __future__ import annotations

import hashlib
from pathlib import Path


def fingerprint_image(path_or_bytes):
    data = Path(path_or_bytes).read_bytes() if isinstance(path_or_bytes,(str,Path)) else path_or_bytes
    return {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}


def build_product_lock(product_name='', product_url='', source_hash=''):
    return {
        'product_name': product_name,
        'product_url': product_url,
        'source_sha256': source_hash,
        'rules': [
            'Preserve exact product identity, proportions, colors, materials, labels and packaging.',
            'Do not invent, replace, redesign, mirror, melt, duplicate or morph the product.',
            'Keep the product clearly visible and actively used whenever the scene calls for use.',
            'The supplied product reference is the visual source of truth.'
        ]
    }


def product_lock_prompt(lock):
    return 'PRODUCT LOCK: ' + ' '.join(lock.get('rules', []))


def product_claims(text):
    return [x for x in ('product','logo','packaging','label','color','shape','material') if x in (text or '').lower()]
