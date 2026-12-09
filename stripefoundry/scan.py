"""汇总整份归档的逐条带巡检结果。"""

from .assessment import assess
from .collection import index

def scrub(manifest, shards):
    return tuple(assess(manifest.layout, hashes, row)
                 for hashes, row in zip(manifest.hashes, index(manifest, shards), strict=True))
