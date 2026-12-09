"""定义编码操作交付给存储宿主的清单和分片。"""

from dataclasses import dataclass
from .manifest import Manifest
from .stripe import Stripe

@dataclass(frozen=True)
class Bundle:
    manifest: Manifest
    shards: tuple[Stripe, ...]
