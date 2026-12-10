"""基准测量 worker：在独立子进程中测量一种（布局 × 负载 × 配置）。

输出一行 JSON：中位延迟、暂存高水位、全进程额外内存峰值（含原生分配）。
计时起点为输入与预留窗口均已就绪、首次交付之前。
"""

import argparse
import hashlib
import json
import os
import random
import resource
import statistics
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, 'host'))

from stripefoundry import Layout
import sfhost

PAYLOAD_SIZES = {
    'full': lambda span: 4 * span,
    'short': lambda span: 3 * span + span // 2 + 17,
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', type=int, required=True)
    parser.add_argument('--parity', type=int, required=True)
    parser.add_argument('--width', type=int, required=True)
    parser.add_argument('--kind', choices=sorted(PAYLOAD_SIZES), required=True)
    parser.add_argument('--group', type=int, required=True)
    parser.add_argument('--config', choices=['old', 't8', 't32'], required=True)
    parser.add_argument('--iters', type=int, default=5)
    args = parser.parse_args()

    layout = Layout(data=args.data, parity=args.parity, width=args.width)
    size = PAYLOAD_SIZES[args.kind](layout.span)
    seed = 'bench:%d:%d:%d:%s:%d' % (args.data, args.parity, args.width,
                                     args.kind, args.group)
    payload = random.Random(seed).randbytes(size)
    windows = sfhost.reserve_windows(layout, size)
    host = sfhost.Host()

    if args.config == 'old':
        def deliver():
            return sfhost.deliver_old(payload, layout, windows)
    else:
        tier = 8192 if args.config == 't8' else 32768

        def deliver():
            return host.encode_windows(payload, layout, windows, staging_limit=tier)

    # 起点：输入与预留窗口均已就绪
    base_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    reference = deliver()  # 预热，不计时
    samples = []
    for _ in range(args.iters):
        start = time.perf_counter_ns()
        text = deliver()
        samples.append(time.perf_counter_ns() - start)
        if text != reference:
            raise SystemExit('delivery not reproducible')
    peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    if args.config == 'old':
        staging = sfhost.measure_old_staging(payload, layout, windows)
    else:
        staging = host.last_stats.staging_highwater

    record = dict(
        layout=[args.data, args.parity, args.width],
        kind=args.kind,
        group=args.group,
        config=args.config,
        payload_size=size,
        median_ns=int(statistics.median(samples)),
        samples_ns=[int(s) for s in samples],
        staging_highwater=int(staging),
        mem_extra_bytes=int((peak_rss - base_rss) * 1024),
        manifest_sha256=hashlib.sha256(reference.encode('ascii')).hexdigest(),
    )
    print(json.dumps(record, sort_keys=True))


if __name__ == '__main__':
    main()
