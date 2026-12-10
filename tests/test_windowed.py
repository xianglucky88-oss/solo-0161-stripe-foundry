"""新旧路径一致性验证：原生入口交付的窗口字节、短尾补位、清单与旧恢复
入口恢复的负载均须与旧路径一致；两档暂存交付同样结果。

运行：python3 tests/test_windowed.py
"""

import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'host'))

from stripefoundry import Layout, dumps, encode, loads, recover
from stripefoundry.stripe import Stripe
import sfhost

LAYOUTS = [Layout(data=8, parity=4, width=4096),
           Layout(data=8, parity=8, width=4096),
           Layout(data=8, parity=4, width=65536),
           Layout(data=8, parity=8, width=65536)]

FAILURES = []


def check(cond, msg):
    if not cond:
        FAILURES.append(msg)
        print('FAIL:', msg)


def payload_for(layout, kind, seed=0):
    span = layout.span
    size = 4 * span if kind == 'full' else 3 * span + span // 2 + 17
    seed_text = '%d:%d:%d:%s:%d' % (layout.data, layout.parity, layout.width, kind, seed)
    return random.Random(seed_text).randbytes(size)


def windows_as_shards(layout, windows):
    return [Stripe(w.stripe, w.slot, bytes(w.view)) for w in windows]


def test_layout_payload(host, layout, kind):
    tag = '%s/%s' % ((layout.data, layout.parity, layout.width), kind)
    payload = payload_for(layout, kind)
    old = encode(payload, layout)
    old_text = dumps(old.manifest)
    slots = layout.slots

    manifests = {}
    window_bytes = {}
    for tier in sfhost.TIERS:
        windows = sfhost.reserve_windows(layout, len(payload))
        manifest = host.encode_windows(payload, layout, windows, staging_limit=tier)
        manifests[tier] = manifest
        window_bytes[tier] = [bytes(w.view) for w in windows]

        # 清单与旧路径逐字节一致，且旧恢复入口可读
        check(manifest == old_text, '%s tier %d: manifest identical to old path' % (tag, tier))
        recovered = recover(loads(manifest), windows_as_shards(layout, windows))
        check(recovered == payload, '%s tier %d: old recover round-trips' % (tag, tier))

        # 每个窗口字节与旧路径分片一致（含短尾补位）
        for w in windows:
            shard = old.shards[w.stripe * slots + w.slot]
            check(bytes(w.view) == shard.data,
                  '%s tier %d: window (%d,%d) bytes match old shard' % (tag, tier, w.stripe, w.slot))

        # 清单容量与实测一致
        check(host.last_stats.manifest_capacity == len(old_text),
              '%s tier %d: manifest capacity exact' % (tag, tier))
        # 暂存高水位不超过档位
        check(host.last_stats.staging_highwater <= tier,
              '%s tier %d: staging highwater within tier' % (tag, tier))

    # 两档交付同样结果
    check(manifests[8192] == manifests[32768], '%s: tiers deliver same manifest' % tag)
    check(window_bytes[8192] == window_bytes[32768], '%s: tiers deliver same windows' % tag)


def test_adjacent_and_canaries(host, layout, kind):
    tag = '%s/%s adjacent' % ((layout.data, layout.parity, layout.width), kind)
    payload = payload_for(layout, kind)
    old = encode(payload, layout)
    stripes = len(old.manifest.hashes)
    slots = layout.slots
    guard = 64
    need = stripes * slots * layout.width
    backing = bytearray(need + 2 * guard)
    for i in range(guard):
        backing[i] = 0xC0
        backing[need + guard + i] = 0xC0
    view = memoryview(backing)[guard:guard + need]
    windows = sfhost.reserve_windows(layout, len(payload), backing=view)
    manifest = host.encode_windows(payload, layout, windows, staging_limit=32768)
    check(manifest == dumps(old.manifest), '%s: manifest identical on tiled buffer' % tag)
    check(all(backing[i] == 0xC0 for i in range(guard)), '%s: leading canaries intact' % tag)
    check(all(backing[need + guard + i] == 0xC0 for i in range(guard)),
          '%s: trailing canaries intact' % tag)
    for w in windows:
        shard = old.shards[w.stripe * slots + w.slot]
        check(bytes(w.view) == shard.data, '%s: tiled window bytes match' % tag)


def test_shuffled(host, layout):
    tag = '%s shuffled' % ((layout.data, layout.parity, layout.width),)
    payload = payload_for(layout, 'short')
    old = encode(payload, layout)
    windows = sfhost.reserve_windows(layout, len(payload))
    rng = random.Random(7)
    rng.shuffle(windows)
    manifest = host.encode_windows(payload, layout, windows, staging_limit=8192)
    check(manifest == dumps(old.manifest), '%s: manifest identical for shuffled windows' % tag)
    slots = layout.slots
    for w in windows:
        shard = old.shards[w.stripe * slots + w.slot]
        check(bytes(w.view) == shard.data, '%s: shuffled window bytes match' % tag)


def test_invalid_preserved(host, layout):
    tag = '%s invalid' % ((layout.data, layout.parity, layout.width),)
    payload = payload_for(layout, 'short')
    windows = sfhost.reserve_windows(layout, len(payload))
    before = [bytes(w.view) for w in windows]

    def attempt(mutate):
        trial = sfhost.reserve_windows(layout, len(payload))
        for w, snap in zip(trial, before):
            w.view[:] = snap
        mutate(trial)
        # 调用前一刻描述符涉及的全部缓冲都须在失败调用后保持原样
        involved = [(w.view, bytes(w.view)) for w in trial]
        try:
            host.encode_windows(payload, layout, trial, staging_limit=8192)
        except sfhost.WindowError:
            pass
        else:
            check(False, '%s: invalid window set rejected' % tag)
            return
        check(all(bytes(view) == snap for view, snap in involved),
              '%s: all windows preserved on error' % tag)

    # 最后一个窗口无效时全部窗口原样保留
    attempt(lambda ws: setattr(ws[-1], 'view', memoryview(bytearray(layout.width + 8))))
    # 重复坐标
    attempt(lambda ws: setattr(ws[1], 'slot', ws[0].slot))
    # 坐标越界
    attempt(lambda ws: setattr(ws[0], 'stripe', 10 ** 6))
    # 重叠窗口（共享同一缓冲的一段）
    def overlap(ws):
        ws[1].view = ws[0].view
    attempt(overlap)


def test_budget_and_empty(host):
    layout = Layout(data=8, parity=8, width=65536)
    # 超过旧归档 4 MiB 编码上限：新旧路径都应拒绝
    too_big = 4 * layout.span + 1
    try:
        encode(b'x' * too_big, layout)
    except ValueError:
        pass
    else:
        check(False, 'old path rejects oversized archive')
    try:
        host.encode_windows(b'x' * too_big, layout, [], staging_limit=8192)
    except sfhost.WindowError:
        pass
    else:
        check(False, 'new path rejects oversized archive')

    # 空负载：无窗口，清单与旧路径一致
    for l in LAYOUTS:
        old_text = dumps(encode(b'', l).manifest)
        manifest = host.encode_windows(b'', l, [], staging_limit=8192)
        check(manifest == old_text, 'empty payload manifest identical')
        check(recover(loads(manifest), []) == b'', 'empty payload recovers empty')


def test_ratio_gate(host):
    """64 KiB 八冗余两种负载：两档暂存高水位分别不超过旧流程的 1/512 与 1/128。"""
    layout = Layout(data=8, parity=8, width=65536)
    for kind in ('full', 'short'):
        payload = payload_for(layout, kind)
        windows = sfhost.reserve_windows(layout, len(payload))
        old_peak = sfhost.measure_old_staging(payload, layout, windows)
        for tier, divisor in ((8192, 512), (32768, 128)):
            host.encode_windows(payload, layout, windows, staging_limit=tier)
            high = host.last_stats.staging_highwater
            check(high <= old_peak // divisor,
                  '64KiB/8-parity %s tier %d: staging %d <= old %d / %d' %
                  (kind, tier, high, old_peak, divisor))
        print('ratio gate %s: old=%d tier8 ok tier32 ok' % (kind, old_peak))


def main():
    host = sfhost.Host()
    for layout in LAYOUTS:
        for kind in ('full', 'short'):
            test_layout_payload(host, layout, kind)
        test_adjacent_and_canaries(host, layout, 'short')
        test_shuffled(host, layout)
        test_invalid_preserved(host, layout)
    test_budget_and_empty(host)
    test_ratio_gate(host)
    if FAILURES:
        print('%d check(s) failed' % len(FAILURES))
        return 1
    print('test_windowed: all checks passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
