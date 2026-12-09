"""将分片摘要与其条带和槽身份相绑定。"""

from .digest import fingerprint

def shard_digest(shard):
    key = shard.number.to_bytes(4, 'big') + shard.slot.to_bytes(2, 'big')
    return fingerprint(key + shard.data)
