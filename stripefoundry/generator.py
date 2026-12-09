"""将 Vandermonde 行归一化成系统生成矩阵。"""

from functools import lru_cache
from .combine import mix
from .field import power
from .inverse import invert

@lru_cache(maxsize=16)
def systematic(data, slots):
    raw = tuple(tuple(power(x, i) for i in range(data)) for x in range(slots))
    basis = invert(raw[:data])
    return tuple(tuple(mix(row, basis, data)) for row in raw)
