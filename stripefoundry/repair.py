"""按需重建损坏和缺失槽并核验待提交内容。"""

from .assessment import assess
from .collection import index
from .combine import mix
from .generator import systematic
from .integrity import shard_digest
from .recovery import recover_stripe
from .stripe import Stripe

def repair(manifest, shards):
    layout = manifest.layout
    matrix = systematic(layout.data, layout.slots)
    patched = []
    for number, shard_map in enumerate(index(manifest, shards)):
        hashes = manifest.hashes[number]
        status = assess(layout, hashes, shard_map)
        changed = sorted(status.missing + status.corrupt)
        if not changed:
            continue
        data = recover_stripe(manifest, number, shard_map, status)
        for slot in changed:
            block = data[slot] if slot < layout.data else mix(matrix[slot], data, layout.width)
            shard = Stripe(number, slot, block)
            if shard_digest(shard) != hashes[slot]:
                raise ValueError(f'stripe {number}: inconsistent patch')
            patched.append(shard)
    return tuple(patched)
