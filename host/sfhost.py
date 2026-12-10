"""参考检查点宿主：为各逻辑槽预留写入窗口，经原生入口一次交齐窗口与清单。

原生入口见 native/include/sf_windows.h（C ABI，C/C++/Rust 均可接入）。
本模块负责：

- 按坐标网格预留等宽写入窗口（可独立分配，也可在同一宿主缓冲中相邻排布）；
- 按每种布局的记录应用默认暂存档位（reports/tier_defaults.json），
  调用方明确指定的档位优先；
- 以与旧流程相同的计量范围统计暂存高水位：宿主侧跨语言传递结构
  （窗口描述数组）加上原生侧上报的工作缓冲峰值；调用前已有的输入、
  预留输出窗口与实际交付的最终清单容量均单列，不计入暂存。
"""

import ctypes
import json
import os

from stripefoundry import Layout, dumps, encode
from stripefoundry.budget import check as budget_check

TIERS = (8192, 32768)

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
DEFAULT_LIB = os.path.join(_ROOT, 'native', 'build', 'libsfwindows.so')
DEFAULT_TIER_FILE = os.path.join(_ROOT, 'reports', 'tier_defaults.json')

# 宿主侧每次交付的固定杂项（输出参数、临时视图等），计入暂存。
_HOST_SLACK = 64


class WindowError(Exception):
    """原生入口拒绝交付时抛出，消息与 sf_strerror 一致。"""


class _CWindow(ctypes.Structure):
    _fields_ = [('ptr', ctypes.c_void_p),
                ('len', ctypes.c_uint64),
                ('stripe', ctypes.c_uint32),
                ('slot', ctypes.c_uint32)]


class _CStats(ctypes.Structure):
    _fields_ = [('native_staging_peak', ctypes.c_uint64)]


class Window:
    """一个逻辑槽的预留写入窗口：坐标加一段连续可写缓冲。"""

    __slots__ = ('stripe', 'slot', 'view')

    def __init__(self, stripe, slot, view):
        if view.readonly or not view.contiguous or view.itemsize != 1:
            raise ValueError('window must be a contiguous writable byte view')
        self.stripe = stripe
        self.slot = slot
        self.view = view

    @property
    def address(self):
        return ctypes.addressof(ctypes.c_char.from_buffer(self.view))


def _layout_key(layout):
    return '%dx%dx%d' % (layout.data, layout.parity, layout.width)


def reserve_windows(layout, payload_size, backing=None):
    """按坐标网格预留全部窗口。

    backing 给出一段整体宿主缓冲时，窗口在其中相邻排布（首尾相接）；
    否则每个窗口独立分配。窗口坐标按条带号、槽号次序生成。
    """
    stripes = budget_check(payload_size, layout)
    windows = []
    if backing is not None:
        need = stripes * layout.slots * layout.width
        if len(backing) < need:
            raise ValueError('backing buffer too small for window grid')
        view = memoryview(backing)
        for number in range(stripes):
            for slot in range(layout.slots):
                start = (number * layout.slots + slot) * layout.width
                windows.append(Window(number, slot, view[start:start + layout.width]))
    else:
        for number in range(stripes):
            for slot in range(layout.slots):
                windows.append(Window(number, slot, memoryview(bytearray(layout.width))))
    return windows


class DeliveryStats:
    """一次交付的暂存计量（与旧流程同一范围）。"""

    __slots__ = ('native_staging_peak', 'host_staging', 'manifest_capacity')

    def __init__(self, native_staging_peak, host_staging, manifest_capacity):
        self.native_staging_peak = native_staging_peak
        self.host_staging = host_staging
        self.manifest_capacity = manifest_capacity

    @property
    def staging_highwater(self):
        return self.native_staging_peak + self.host_staging


class Host:
    """加载原生入口并按暂存档位交付窗口与清单。"""

    def __init__(self, lib_path=None, tier_file=None):
        lib = ctypes.CDLL(lib_path or DEFAULT_LIB)
        lib.sf_strerror.restype = ctypes.c_char_p
        lib.sf_strerror.argtypes = [ctypes.c_int]
        lib.sf_manifest_size.restype = ctypes.c_uint64
        lib.sf_manifest_size.argtypes = [ctypes.c_uint32] * 3 + [ctypes.c_uint64]
        lib.sf_encode_windows.restype = ctypes.c_int
        lib.sf_encode_windows.argtypes = [
            ctypes.c_char_p, ctypes.c_uint64,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.POINTER(_CWindow), ctypes.c_uint64, ctypes.c_uint64,
            ctypes.c_char_p, ctypes.c_uint64,
            ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(_CStats)]
        self._lib = lib
        path = tier_file or DEFAULT_TIER_FILE
        self._tier_defaults = {}
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as fh:
                self._tier_defaults = json.load(fh).get('defaults', {})
        self.last_stats = None

    def default_staging_limit(self, layout):
        """按每种布局的测量记录给出默认档位；无记录时取 8 KiB。"""
        return int(self._tier_defaults.get(_layout_key(layout), TIERS[0]))

    def encode_windows(self, payload, layout, windows, staging_limit=None):
        """一次调用填好全部窗口并返回旧恢复入口可读的清单文本。

        staging_limit 须为 8 KiB 或 32 KiB 整档；缺省时按布局记录应用
        默认档位。窗口坐标集合须齐全且唯一；任一窗口无效时全部窗口
        保持原样。
        """
        if staging_limit is None:
            staging_limit = self.default_staging_limit(layout)
        if staging_limit not in TIERS:
            raise ValueError('staging limit must be one of %r' % (TIERS,))
        count = len(windows)
        host_staging = ctypes.sizeof(_CWindow) * count + _HOST_SLACK
        budget = staging_limit - host_staging
        if budget <= 0:
            raise ValueError('staging limit too small for window array')
        array = (_CWindow * count)()
        for index, window in enumerate(windows):
            array[index].ptr = window.address
            array[index].len = window.view.nbytes
            array[index].stripe = window.stripe
            array[index].slot = window.slot
        capacity = self._lib.sf_manifest_size(layout.data, layout.parity,
                                              layout.width, len(payload))
        if not capacity:
            raise WindowError('invalid layout or payload exceeds archive budget')
        manifest = ctypes.create_string_buffer(capacity)
        manifest_len = ctypes.c_uint64(0)
        stats = _CStats()
        rc = self._lib.sf_encode_windows(payload, len(payload),
                                         layout.data, layout.parity, layout.width,
                                         array, count, budget,
                                         manifest, capacity,
                                         ctypes.byref(manifest_len), ctypes.byref(stats))
        if rc != 0:
            raise WindowError(self._lib.sf_strerror(rc).decode('ascii'))
        self.last_stats = DeliveryStats(stats.native_staging_peak, host_staging, capacity)
        # 最终清单容量单列：此处的一次性转换即交付的清单本身，不产生额外副本。
        return str(memoryview(manifest)[:manifest_len.value], 'ascii')


def deliver_old(payload, layout, windows):
    """旧流程：encode 返回分片与清单，宿主把分片逐槽拷贝进预留窗口。"""
    bundle = encode(payload, layout)
    slots = layout.slots
    for window in windows:
        shard = bundle.shards[window.stripe * slots + window.slot]
        window.view[:] = shard.data
    return dumps(bundle.manifest)


def measure_old_staging(payload, layout, windows):
    """旧流程交付窗口与清单所需的暂存高水位（tracemalloc 口径）。

    输入负载与预留窗口在计量前已存在，最终清单容量单列；
    分片作为窗口内容的额外副本计入工作缓冲。
    """
    import tracemalloc
    tracemalloc.start()
    bundle = encode(payload, layout)
    slots = layout.slots
    for window in windows:
        shard = bundle.shards[window.stripe * slots + window.slot]
        window.view[:] = shard.data
    # 分片（窗口内容的额外副本）存活期间的峰值即旧流程暂存高水位；
    # 此后的 dumps 产出最终清单，其容量单列，不计入。
    peak = tracemalloc.get_traced_memory()[1]
    manifest = dumps(bundle.manifest)
    del bundle, manifest
    tracemalloc.stop()
    return peak
