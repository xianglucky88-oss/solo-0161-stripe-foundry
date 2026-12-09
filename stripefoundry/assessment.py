"""区分缺失、损坏和通过清单验证的输入槽。"""

from dataclasses import dataclass
from .integrity import shard_digest

@dataclass(frozen=True)
class Assessment:
    good: tuple[int, ...]
    missing: tuple[int, ...]
    corrupt: tuple[int, ...]

def assess(layout, hashes, shards):
    good, missing, corrupt = [], [], []
    for slot, expected in enumerate(hashes):
        shard = shards.get(slot)
        if shard is None:
            missing.append(slot)
        elif len(shard.data) != layout.width or shard_digest(shard) != expected:
            corrupt.append(slot)
        else:
            good.append(slot)
    return Assessment(tuple(good), tuple(missing), tuple(corrupt))
