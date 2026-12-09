"""验证重建系统数据与清单的逐槽身份。"""

from .integrity import shard_digest
from .stripe import Stripe

def verify(number, blocks, hashes):
    for slot, block in enumerate(blocks):
        if shard_digest(Stripe(number, slot, block)) != hashes[slot]:
            raise ValueError(f'stripe {number}: inconsistent reconstruction')
