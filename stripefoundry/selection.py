"""挑选足够多可用槽并附带失效条带号。"""

class Unrecoverable(ValueError):
    pass

def choose(layout, number, status):
    if len(status.good) < layout.data:
        raise Unrecoverable(f'stripe {number}: need {layout.data} verified shards, got {len(status.good)}')
    return status.good[:layout.data]
