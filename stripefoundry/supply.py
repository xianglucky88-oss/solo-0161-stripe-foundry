"""解析供片记录并只保留请求相交条带的分片。"""

from .stripe import Stripe
from .tokens import Truncated

RECORD_HEADER = 6

class Duplicate(ValueError):
    """同一坐标重复出现。"""

def encode(shard):
    return shard.number.to_bytes(4, 'big') + shard.slot.to_bytes(2, 'big') + shard.data

class Collector:
    """按预告槽宽切分记录，重复坐标被拒绝，无关记录不保留。"""

    def __init__(self, layout, first, last):
        self._width = layout.width
        self._slots = layout.slots
        self._first = first
        self._last = last
        self.shards = {}

    def feed(self, buffer):
        record = RECORD_HEADER + self._width
        while len(buffer) >= record:
            number = int.from_bytes(buffer[0:4], 'big')
            slot = int.from_bytes(buffer[4:6], 'big')
            data = bytes(buffer[6:record])
            del buffer[:record]
            if self._first is None or not self._first <= number <= self._last or slot >= self._slots:
                continue
            stripe = self.shards.setdefault(number, {})
            if slot in stripe:
                raise Duplicate(f'duplicate shard coordinate {number}:{slot}')
            stripe[slot] = Stripe(number, slot, data)

    def finish(self, buffer):
        self.feed(buffer)
        if buffer:
            raise Truncated(f'supply ended with {len(buffer)} trailing bytes')
