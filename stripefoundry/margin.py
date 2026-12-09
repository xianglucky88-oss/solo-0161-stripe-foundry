"""计算损失指定故障域后仍可承受的额外擦除数。"""

from collections import Counter

def domain_margins(layout, assignments):
    if len(assignments) != layout.slots:
        raise ValueError('placement has wrong slot count')
    return {domain: layout.parity - count for domain, count in Counter(assignments).items()}
