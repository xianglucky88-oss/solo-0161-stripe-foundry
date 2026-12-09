"""将有限槽均匀轮转分配给可辨识故障域。"""

def assign(layout, domains):
    domains = tuple(domains)
    if not domains or any(not isinstance(d, str) or not d for d in domains) or len(set(domains)) != len(domains):
        raise ValueError('failure domains must have distinct names')
    return tuple(domains[slot % len(domains)] for slot in range(layout.slots))
