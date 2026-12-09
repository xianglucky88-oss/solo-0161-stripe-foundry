"""为分片提供条带号与槽号两个坐标。"""

from dataclasses import dataclass

@dataclass(frozen=True)
class Stripe:
    number: int
    slot: int
    data: bytes
