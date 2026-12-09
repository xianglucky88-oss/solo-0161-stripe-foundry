"""约束每条带的数据槽数、奇偶槽数和字节宽度。"""

from dataclasses import dataclass

@dataclass(frozen=True)
class Layout:
    data: int
    parity: int
    width: int

    def __post_init__(self):
        if any(type(v) is not int or v < 1 for v in (self.data, self.parity, self.width)):
            raise ValueError('layout dimensions must be positive integers')
        if self.slots > 255 or self.width > 65536:
            raise ValueError('layout exceeds field or shard limits')

    @property
    def slots(self):
        return self.data + self.parity

    @property
    def span(self):
        return self.data * self.width
