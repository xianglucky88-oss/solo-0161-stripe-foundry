"""按条带收集分片并拒绝重复或游离的槽位。"""

from .stripe import Stripe

def index(manifest, shards):
    rows = [{} for _ in manifest.hashes]
    for shard in shards:
        if (not isinstance(shard, Stripe) or type(shard.number) is not int or type(shard.slot) is not int
                or not 0 <= shard.number < len(rows) or not 0 <= shard.slot < manifest.layout.slots
                or not isinstance(shard.data, bytes)):
            raise ValueError('invalid shard coordinate or payload')
        stripe = rows[shard.number]
        if shard.slot in stripe:
            raise ValueError('duplicate shard coordinate')
        stripe[shard.slot] = shard
    return rows
