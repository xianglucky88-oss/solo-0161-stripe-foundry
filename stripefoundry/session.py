"""协调两路独立字节流完成区间恢复并区分失败类别。"""

import codecs
from dataclasses import dataclass

from . import announce, supply
from .assembly import Assembly
from .assessment import assess
from .budget import MAX_BYTES, MAX_SHARDS
from .decoded import verify
from .layout import Layout
from .reconstruction import rebuild
from .selection import Unrecoverable, choose
from .tokens import Truncated

CATEGORIES = ('manifest', 'truncated', 'duplicate', 'insufficient', 'identity', 'supply')

class Failure(ValueError):
    """单一可区分的恢复失败类别。"""

    def __init__(self, category, message):
        if category not in CATEGORIES:
            raise ValueError(f'unknown failure category {category!r}')
        super().__init__(message)
        self.category = category

class NotReady(RuntimeError):
    """两路尚未都合法收尾。"""

@dataclass(frozen=True)
class Confirmation:
    """清单收尾后独立给出的确认结果。"""
    layout: Layout
    size: int
    payload_hash: str
    hashes: tuple

_RAW_SUPPLY_CAP = MAX_BYTES + MAX_SHARDS * supply.RECORD_HEADER

class Session:
    """发布与供片两路独立就绪、暂停与切分的区间恢复请求。"""

    def __init__(self, start, stop):
        if type(start) is not int or type(stop) is not int or not 0 <= start <= stop:
            raise ValueError('invalid byte range')
        self._start = start
        self._stop = stop
        self._publish_buffer = bytearray()
        self._publish_done = False
        self._publish_error = None
        self._decoder = codecs.getincrementaldecoder('utf-8')()
        self._announced = None
        self._window = (None, None)
        self._assembly = None
        self._confirmation = None
        self._supply_buffer = bytearray()
        self._supply_done = False
        self._supply_error = None
        self._collector = None

    def feed_publish(self, data):
        if self._publish_error is not None:
            raise self._publish_error
        if self._publish_done:
            raise ValueError('publish channel already finished')
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ValueError('publish feed must be bytes')
        try:
            self._publish_buffer += data
            self._pump_publish()
        except ValueError as exc:
            self._publish_error = exc
            raise

    def finish_publish(self):
        if self._publish_error is not None:
            raise self._publish_error
        if self._publish_done:
            return self._confirmation
        try:
            if self._announced is None:
                raise Failure('truncated', 'publish channel ended inside the announcement')
            try:
                tail = self._decoder.decode(b'', True)
            except UnicodeDecodeError as exc:
                raise Failure('truncated', 'publish channel ended inside a UTF-8 sequence') from exc
            if tail:
                self._feed_assembly(tail)
            try:
                layout, size, payload_hash, hashes = self._assembly.finish()
            except Truncated as exc:
                raise Failure('truncated', str(exc)) from exc
            except ValueError as exc:
                raise Failure('manifest', str(exc)) from exc
            self._confirmation = Confirmation(layout, size, payload_hash, hashes)
            self._publish_done = True
            return self._confirmation
        except Failure as exc:
            self._publish_error = exc
            raise

    def feed_supply(self, data):
        if self._supply_error is not None:
            raise self._supply_error
        if self._supply_done:
            raise ValueError('supply channel already finished')
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ValueError('supply feed must be bytes')
        try:
            self._supply_buffer += data
            self._pump_supply()
        except Failure as exc:
            self._supply_error = exc
            raise

    def finish_supply(self):
        if self._supply_error is not None:
            raise self._supply_error
        if self._supply_done:
            return
        try:
            self._ensure_collector()
            if self._collector is not None:
                try:
                    self._collector.finish(self._supply_buffer)
                except supply.Duplicate as exc:
                    raise Failure('duplicate', str(exc)) from exc
                except Truncated as exc:
                    raise Failure('truncated', str(exc)) from exc
            self._supply_done = True
        except Failure as exc:
            self._supply_error = exc
            raise

    def result(self):
        if self._publish_error is not None:
            raise self._publish_error
        if self._supply_error is not None:
            raise self._supply_error
        if not self._publish_done:
            raise NotReady('publish channel not finished')
        if not self._supply_done:
            raise NotReady('supply channel not finished')
        self._ensure_collector()
        try:
            self._collector.finish(self._supply_buffer)
        except supply.Duplicate as exc:
            self._supply_error = Failure('duplicate', str(exc))
            raise self._supply_error from exc
        except Truncated as exc:
            self._supply_error = Failure('truncated', str(exc))
            raise self._supply_error from exc
        layout, _ = self._announced
        first, last = self._window
        if first is None:
            return b''
        blocks = []
        for index in range(first, last + 1):
            row = self._collector.shards.get(index, {})
            expected = self._confirmation.hashes[index - first]
            status = assess(layout, expected, row)
            try:
                selected = choose(layout, index, status)
            except Unrecoverable as exc:
                raise Failure('insufficient', str(exc)) from exc
            rebuilt = rebuild(layout, row, selected)
            try:
                verify(index, rebuilt, expected)
            except ValueError as exc:
                raise Failure('identity', str(exc)) from exc
            blocks.extend(rebuilt)
        offset = self._start - first * layout.span
        return b''.join(blocks)[offset:offset + self._stop - self._start]

    def _pump_publish(self):
        if self._announced is None:
            if len(self._publish_buffer) < announce.SIZE:
                return
            header = bytes(self._publish_buffer[:announce.SIZE])
            del self._publish_buffer[:announce.SIZE]
            try:
                layout, size = announce.parse(header)
            except ValueError as exc:
                raise Failure('manifest', str(exc)) from exc
            if self._stop > size:
                raise ValueError('invalid byte range')
            self._announced = (layout, size)
            if self._start == self._stop:
                self._window = (None, None)
            else:
                self._window = (self._start // layout.span, (self._stop - 1) // layout.span)
            self._assembly = Assembly(layout, size, *self._window)
            self._pump_supply_safely()
        if self._publish_buffer:
            try:
                text = self._decoder.decode(bytes(self._publish_buffer))
            except UnicodeDecodeError as exc:
                raise Failure('manifest', f'manifest is not valid UTF-8: {exc}') from exc
            self._publish_buffer.clear()
            self._feed_assembly(text)

    def _feed_assembly(self, text):
        try:
            self._assembly.feed(text)
        except Truncated as exc:
            raise Failure('truncated', str(exc)) from exc
        except ValueError as exc:
            raise Failure('manifest', str(exc)) from exc

    def _ensure_collector(self):
        if self._collector is None and self._announced is not None:
            layout, _ = self._announced
            self._collector = supply.Collector(layout, *self._window)

    def _pump_supply(self):
        self._ensure_collector()
        if self._collector is None:
            if len(self._supply_buffer) > _RAW_SUPPLY_CAP:
                raise Failure('supply', 'supply exceeds the archive byte budget')
            return
        try:
            self._collector.feed(self._supply_buffer)
        except supply.Duplicate as exc:
            raise Failure('duplicate', str(exc)) from exc

    def _pump_supply_safely(self):
        if self._supply_error is None:
            try:
                self._pump_supply()
            except Failure as exc:
                self._supply_error = exc
