"""限制单次存储操作的内存数据量和条带数。"""

MAX_BYTES = 4 * 1024 * 1024
MAX_STRIPES = 8192
MAX_SHARDS = 100_000

def check(size, layout):
    stripes = (size + layout.span - 1) // layout.span
    if size < 0 or stripes > MAX_STRIPES or stripes * layout.slots > MAX_SHARDS or stripes * layout.slots * layout.width > MAX_BYTES:
        raise ValueError('archive exceeds stripe or byte budget')
    return stripes
