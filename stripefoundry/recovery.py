"""按清单恢复一个条带或完整检查点。"""

from .assessment import assess
from .collection import index
from .decoded import verify
from .join import reassemble
from .reconstruction import rebuild
from .selection import choose

def recover_stripe(manifest, number, shards, assessment=None):
    layout = manifest.layout
    hashes = manifest.hashes[number]
    status = assessment if assessment is not None else assess(layout, hashes, shards)
    blocks = rebuild(layout, shards, choose(layout, number, status))
    verify(number, blocks, hashes)
    return blocks

def recover(manifest, shards):
    return reassemble(manifest, (recover_stripe(manifest, i, row)
                                 for i, row in enumerate(index(manifest, shards))))
