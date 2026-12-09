"""创建按槽寻址的系统码分片及独立清单。"""

from . import budget
from .bundle import Bundle
from .combine import mix
from .digest import fingerprint
from .generator import systematic
from .integrity import shard_digest
from .manifest import Manifest
from .split import partition
from .stripe import Stripe

def encode(payload, layout):
    if not isinstance(payload, bytes):
        raise ValueError('payload must be bytes')
    budget.check(len(payload), layout)
    rows = systematic(layout.data, layout.slots)
    shards = []
    hashes = []
    for number, blocks in enumerate(partition(payload, layout)):
        parity = tuple(mix(row, blocks, layout.width) for row in rows[layout.data:])
        stripe = tuple(Stripe(number, slot, block) for slot, block in enumerate(blocks + parity))
        shards.extend(stripe)
        hashes.append(tuple(map(shard_digest, stripe)))
    return Bundle(Manifest(layout, len(payload), fingerprint(payload), tuple(hashes)), tuple(shards))
