"""性能报告：同机同宿主条件下，旧流程与两档暂存的端到端交付对比。

对每种布局（8 数据槽 × 4/8 冗余槽 × 4/64 KiB 槽宽）和两种固定负载
（四个完整条带；前三条带完整、末条带半条带加十七字节），各测五组
可配对记录：同组内三种配置使用相同输入与相同时延统计口径，分别
记录中位延迟、暂存高水位与全进程额外内存峰值（含原生分配）。

输出：
  reports/performance.json   全部记录与派生指标
  reports/performance.md     可读报告
  reports/tier_defaults.json 每种布局的默认档位（宿主据以应用）

运行：python3 tools/bench.py
"""

import json
import os
import statistics
import subprocess
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_WORKER = os.path.join(_ROOT, 'tools', 'bench_worker.py')
_REPORTS = os.path.join(_ROOT, 'reports')

LAYOUTS = [(8, 4, 4096), (8, 8, 4096), (8, 4, 65536), (8, 8, 65536)]
KINDS = ['full', 'short']
KIND_LABELS = {'full': '四个完整条带', 'short': '三条带完整+半条带+17 字节'}
CONFIGS = ['old', 't8', 't32']
CONFIG_LABELS = {'old': '旧流程', 't8': '8 KiB 档', 't32': '32 KiB 档'}
GROUPS = 5
ITERS = 5


def run_worker(layout, kind, group, config):
    data, parity, width = layout
    cmd = [sys.executable, _WORKER,
           '--data', str(data), '--parity', str(parity), '--width', str(width),
           '--kind', kind, '--group', str(group), '--config', config,
           '--iters', str(ITERS)]
    out = subprocess.run(cmd, capture_output=True, text=True, cwd=_ROOT, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def collect():
    records = {}
    total = len(LAYOUTS) * len(KINDS) * GROUPS * len(CONFIGS)
    done = 0
    for layout in LAYOUTS:
        lkey = '%dx%dx%d' % layout
        records[lkey] = {}
        for kind in KINDS:
            records[lkey][kind] = []
            for group in range(GROUPS):
                entry = {}
                for config in CONFIGS:
                    rec = run_worker(layout, kind, group, config)
                    entry[config] = rec
                    done += 1
                    print('[%d/%d] %s %s g%d %s: %.3f ms, staging %d, mem %+d'
                          % (done, total, lkey, kind, group, config,
                             rec['median_ns'] / 1e6, rec['staging_highwater'],
                             rec['mem_extra_bytes']), flush=True)
                # 同组三种配置须交付同一清单
                digests = {entry[c]['manifest_sha256'] for c in CONFIGS}
                if len(digests) != 1:
                    raise SystemExit('manifest mismatch within group %s %s g%d'
                                     % (lkey, kind, group))
                records[lkey][kind].append(entry)
    return records


def evaluate(records):
    """比例门槛与每种布局的默认档位。"""
    gates = []
    defaults = {}
    evidence = {}
    for lkey, by_kind in records.items():
        data, parity, width = (int(v) for v in lkey.split('x'))
        if (data, parity, width) == (8, 8, 65536):
            for kind in KINDS:
                for group, entry in enumerate(by_kind[kind]):
                    old = entry['old']['staging_highwater']
                    for config, divisor in (('t8', 512), ('t32', 128)):
                        high = entry[config]['staging_highwater']
                        ok = high <= old / divisor
                        gates.append(dict(layout=lkey, kind=kind, group=group,
                                          config=config, staging=high,
                                          old_staging=old, divisor=divisor, ok=ok))
        wins = {}
        for kind in KINDS:
            count = 0
            for entry in by_kind[kind]:
                t8 = entry['t8']['median_ns']
                t32 = entry['t32']['median_ns']
                if t32 <= t8 * 0.95:
                    count += 1
            wins[kind] = count
        use_32k = wins['full'] >= 4 and wins['short'] >= 4
        defaults[lkey] = 32768 if use_32k else 8192
        evidence[lkey] = wins
    return gates, defaults, evidence


def med(values):
    return statistics.median(values)


def summarize(records):
    summary = {}
    for lkey, by_kind in records.items():
        summary[lkey] = {}
        for kind in KINDS:
            row = {}
            for config in CONFIGS:
                row[config] = dict(
                    median_ms=med([e[config]['median_ns'] for e in by_kind[kind]]) / 1e6,
                    staging=max(e[config]['staging_highwater'] for e in by_kind[kind]),
                    mem_extra=max(e[config]['mem_extra_bytes'] for e in by_kind[kind]),
                )
            old = row['old']
            for config in ('t8', 't32'):
                row[config]['latency_vs_old'] = row[config]['median_ms'] / old['median_ms']
                row[config]['mem_vs_old'] = ((row[config]['mem_extra'] - old['mem_extra'])
                                             / old['mem_extra'] if old['mem_extra'] else 0.0)
            summary[lkey][kind] = row
    return summary


def fmt_ms(value):
    return '%.3f' % value


def fmt_bytes(value):
    if value >= 1024 * 1024:
        return '%.2f MiB' % (value / 1024 / 1024)
    if value >= 1024:
        return '%.1f KiB' % (value / 1024)
    return '%d B' % value


def write_markdown(path, records, summary, gates, defaults, evidence):
    lines = []
    lines.append('# 原生窗口交付性能报告')
    lines.append('')
    lines.append('同机、同宿主条件下测量；比较范围为窗口和清单全部可用的端到端交付，'
                 '计时起点为输入与预留窗口均已就绪。每种布局与负载各五组可配对记录，'
                 '同组内旧流程与两档使用相同输入和时延统计口径（每组 %d 次计时取中位，'
                 '前置 1 次预热）。' % ITERS)
    lines.append('')
    lines.append('计量范围（新旧流程一致）：暂存高水位为一次调用内宿主侧与原生侧为本次'
                 '交付同时占用的全部工作缓冲容量之和的峰值，含跨语言传递结构、生成摘要'
                 '所用暂存与本次占用的复用缓冲；调用前已有的输入、预留输出窗口与实际'
                 '交付的最终清单容量单列，不计入；输入、窗口内容或清单的额外副本计入'
                 '工作缓冲。全进程额外内存峰值为交付前后进程 RSS 高水位之差，包含原生'
                 '分配。')
    lines.append('')
    lines.append('负载：整尾 = 四个完整条带；短尾 = 前三条带完整、末条带半条带加十七字节。')
    lines.append('')
    for lkey in records:
        data, parity, width = (int(v) for v in lkey.split('x'))
        lines.append('## 布局 %d 数据槽 + %d 冗余槽，槽宽 %d KiB'
                     % (data, parity, width // 1024))
        for kind in KINDS:
            lines.append('')
            lines.append('### %s（%s）' % (KIND_LABELS[kind], '整尾' if kind == 'full' else '短尾'))
            lines.append('')
            lines.append('| 组 | 配置 | 中位延迟 (ms) | 暂存高水位 | 额外内存峰值 |')
            lines.append('| --- | --- | ---: | ---: | ---: |')
            for group, entry in enumerate(records[lkey][kind]):
                for config in CONFIGS:
                    rec = entry[config]
                    lines.append('| %d | %s | %s | %s | %s |'
                                 % (group + 1, CONFIG_LABELS[config],
                                    fmt_ms(rec['median_ns'] / 1e6),
                                    fmt_bytes(rec['staging_highwater']),
                                    fmt_bytes(rec['mem_extra_bytes'])))
            row = summary[lkey][kind]
            lines.append('')
            lines.append('| 汇总 | 中位延迟 (ms) | 暂存高水位 | 额外内存峰值 | 延迟/旧流程 | 内存变化 |')
            lines.append('| --- | ---: | ---: | ---: | ---: | ---: |')
            for config in CONFIGS:
                r = row[config]
                if config == 'old':
                    lines.append('| %s | %s | %s | %s | — | — |'
                                 % (CONFIG_LABELS[config], fmt_ms(r['median_ms']),
                                    fmt_bytes(r['staging']), fmt_bytes(r['mem_extra'])))
                else:
                    lines.append('| %s | %s | %s | %s | %.4f× | %+.1f%% |'
                                 % (CONFIG_LABELS[config], fmt_ms(r['median_ms']),
                                    fmt_bytes(r['staging']), fmt_bytes(r['mem_extra']),
                                    r['latency_vs_old'], r['mem_vs_old'] * 100))
        wins = evidence[lkey]
        lines.append('')
        lines.append('默认档位：整尾 5 组中 %d 组、短尾 5 组中 %d 组显示 32 KiB 档中位'
                     '延迟比同组 8 KiB 档低至少 5%%；该布局默认 **%s**（调用方明确指定'
                     '的档位优先）。'
                     % (wins['full'], wins['short'],
                        '32 KiB' if defaults[lkey] == 32768 else '8 KiB'))
        lines.append('')
    lines.append('## 暂存比例门槛（64 KiB 槽宽 + 8 冗余槽）')
    lines.append('')
    lines.append('| 负载 | 组 | 配置 | 暂存高水位 | 旧流程暂存 | 上限 | 结论 |')
    lines.append('| --- | ---: | --- | ---: | ---: | ---: | --- |')
    for gate in gates:
        lines.append('| %s | %d | %s | %s | %s | 旧流程的 1/%d（%s） | %s |'
                     % ('整尾' if gate['kind'] == 'full' else '短尾',
                        gate['group'] + 1, CONFIG_LABELS[gate['config']],
                        fmt_bytes(gate['staging']), fmt_bytes(gate['old_staging']),
                        gate['divisor'], fmt_bytes(gate['old_staging'] // gate['divisor']),
                        '通过' if gate['ok'] else '**未通过**'))
    lines.append('')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines))


def main():
    os.makedirs(_REPORTS, exist_ok=True)
    if '--render-only' in sys.argv:
        with open(os.path.join(_REPORTS, 'performance.json'), 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        write_markdown(os.path.join(_REPORTS, 'performance.md'),
                       data['records'], data['summary'], data['gates'],
                       data['defaults'], data['evidence'])
        print('rendered reports/performance.md from performance.json')
        return 0
    records = collect()
    gates, defaults, evidence = evaluate(records)
    summary = summarize(records)
    failed = [g for g in gates if not g['ok']]

    with open(os.path.join(_REPORTS, 'performance.json'), 'w', encoding='utf-8') as fh:
        json.dump(dict(records=records, summary=summary, gates=gates,
                       defaults=defaults, evidence=evidence),
                  fh, indent=2, sort_keys=True)
    with open(os.path.join(_REPORTS, 'tier_defaults.json'), 'w', encoding='utf-8') as fh:
        json.dump(dict(defaults=defaults, evidence=evidence,
                       rule='整尾与短尾各有至少四组显示 32 KiB 档中位延迟比同组 8 KiB 档低至少 5% 时默认 32 KiB，否则默认 8 KiB；调用方指定优先'),
                  fh, ensure_ascii=False, indent=2, sort_keys=True)
    write_markdown(os.path.join(_REPORTS, 'performance.md'),
                   records, summary, gates, defaults, evidence)

    print()
    for lkey in records:
        print('layout %s: default tier %d (wins full=%d/5 short=%d/5)'
              % (lkey, defaults[lkey], evidence[lkey]['full'], evidence[lkey]['short']))
    for gate in gates:
        print('gate %s %s g%d %s: %d <= %d/%d %s'
              % (gate['layout'], gate['kind'], gate['group'], gate['config'],
                 gate['staging'], gate['old_staging'], gate['divisor'],
                 'OK' if gate['ok'] else 'FAIL'))
    if failed:
        print('STAGING RATIO GATES FAILED: %d' % len(failed))
        return 1
    print('all staging ratio gates passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
