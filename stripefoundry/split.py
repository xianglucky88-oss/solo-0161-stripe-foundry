"""划分原负载并按照数据槽宽度填充短尾。"""

def partition(payload, layout):
    for start in range(0, len(payload), layout.span):
        stripe = payload[start:start + layout.span].ljust(layout.span, b'\0')
        yield tuple(stripe[i:i + layout.width] for i in range(0, layout.span, layout.width))
