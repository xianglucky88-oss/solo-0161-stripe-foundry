"""自包含检查点归档的顺序二进制格式（SFARC v1）与流式接收恢复。

本模块在旧的“独立清单 JSON + 槽分片”语义之上增加一层顺序二进制容器，
使发送端可以把一份完整检查点写成单个自包含文件，接收端按记录顺序读取、
逐条核对槽身份，并只保留单个条带规模的工作内存完成恢复。

格式合同（公开）
================

归档是一条顺序字节流，逻辑布局为::

    Header(32) | ManifestRecord(1) | SlotRecord(s) * H | EndRecord(1)

所有多字节整数均为大端（big-endian）。

固定头 Header（32 字节）
------------------------

======  ======  ===============  ==================================================
偏移    长度    字段             范围与语义
======  ======  ===============  ==================================================
0       8       magic            公开头标识，固定 ``b"STRFARCH"``
8       1       version          归档格式版本，固定 ``1``（``ARCHIVE_VERSION``）
9       1       header_size      固定 ``32``
10      2       flags            保留位，v1 必须为 ``0``
12      1       data             每条带数据槽数 k，正整数，k+m <= 255
13      1       parity           每条带奇偶槽数 m，正整数
14      4       width            槽宽 w，1..65536（u32，可容纳 65536）
18      4       stripe_count S   ``ceil(N / (k*w))``，0..8192
22      4       slot_count H     ``S*(k+m)``，0..100000
26      4       payload_size N   原负载有效长度（短尾填充不计），0..4 MiB
30      2       reserved         保留，必须为 ``0``
======  ======  ===============  ==================================================

头部声明必须通过旧 :mod:`stripefoundry.budget` 合同：``S`` 等于
``budget.check(N, Layout(k, m, w))`` 返回的条带数，``H == S*(k+m)``，
且 ``S <= 8192``、``H <= 100000``、``H*w <= 4 MiB``。

记录帧 Record frame（6 字节帧头 + 负载）
----------------------------------------

========  =====  ===========  ==========================================
偏移      长度   字段          语义
========  =====  ===========  ==========================================
0         1      record_type   ``1`` = MANIFEST，``2`` = SLOT，``0xEE`` = END
1         1      flags         保留，必须为 ``0``
2         4      length        负载字节数（u32 BE），接收端按类型与额度校验
========  =====  ===========  ==========================================

清单记录 MANIFEST（type=1）
    负载是 :func:`stripefoundry.wire.dumps` 产出的 UTF-8 JSON，即旧清单
    JSON 版本 1：字段恰好为 ``version=1``、``layout=[k,m,w]``、
    ``size=N``、``payload_hash``（原负载 SHA-256 十六进制）、
    ``hashes``（每条带一行、每槽一个与坐标绑定的 SHA-256）。
    负载长度范围 1..16 MiB，沿用 :func:`stripefoundry.wire.loads` 上限。
    清单是槽身份与全档摘要的可信合同；二进制头中的计数必须与其一致。

槽记录 SLOT（type=2）
    负载固定为 ``stripe_number`` u32 BE（4 字节）+ ``slot_number`` u16 BE
    （2 字节）+ 恰好 ``width`` 字节槽数据（含短尾零填充），因此帧长度必须
    恰为 ``6 + width``。坐标范围 ``0 <= stripe_number < S``、
    ``0 <= slot_number < k+m``。记录必须按 ``(stripe, slot)`` 规范顺序
    排列（条带升序、条带内槽号升序），同一坐标不得出现两次。

    槽摘要完全沿用旧规则 :func:`stripefoundry.integrity.shard_digest`::

        sha256(stripe_number.to_bytes(4, 'big')
               + slot_number.to_bytes(2, 'big') + slot_data)

    它与清单 ``hashes[stripe][slot]`` 绑定；坐标就是记录负载内的身份字段。

结束条件 END（type=0xEE）
    END 记录负载长度为 0、flags 为 0。完整归档关闭当且仅当：读到一条
    MANIFEST、恰好 ``H`` 条坐标合法且不重复的 SLOT、一条合法 END，并且
    END 之后流中没有任何字节。任何记录在帧头或负载读完前遇到 EOF 都按
    截断报告；END 提前出现或 END 后有尾随字节同样是结构错误。

有限字节额度
------------
接收端读完清单帧长度后，按合法布局计算本归档的精确额度::

    quota = 32 + (6 + manifest_length)
            + H * (6 + 6 + width)      # 每条槽记录：帧头 + 身份 + 定宽数据
            + 6                        # END 帧

任何声明长度、读取与分配都不得越过 ``quota``；另有全局硬上限
:data:`MAX_ARCHIVE_BYTES`（按旧预算极限推导，约 22 MiB）。不可信的长度
字段永远不会直接驱动超大分配。

恢复语义
--------
结构合法但某槽字节损坏时，逐条带沿用旧流程：按清单逐槽核对身份摘要，
损坏/缺失槽按擦除处理，选取至少 ``k`` 个已验证槽，用 GF(256) 系统码
重建系统数据槽并再次核对逐槽身份，最后只对 ``N`` 个原负载有效字节
（最后一条带的短尾零填充剔除）计算 SHA-256 并与 ``payload_hash`` 比对。
数据通路每次只持有一个条带的槽块与重建块，内存不随总条带数增长。
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator

from .budget import MAX_BYTES, MAX_SHARDS, MAX_STRIPES, check as budget_check
from .digest import fingerprint
from .layout import Layout
from .manifest import Manifest
from .recovery import recover_stripe
from .selection import Unrecoverable
from .stripe import Stripe
from . import wire

# ---------------------------------------------------------------------------
# 公开常量与长度范围
# ---------------------------------------------------------------------------

MAGIC = b"STRFARCH"
"""公开头标识（8 字节）。"""

ARCHIVE_MAGIC = MAGIC
HEADER_MAGIC = MAGIC

ARCHIVE_VERSION = 1
"""归档二进制格式版本。"""

FORMAT_VERSION = ARCHIVE_VERSION
VERSION = ARCHIVE_VERSION

HEADER_SIZE = 32
MAX_WIDTH = 65536
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
"""清单记录负载长度上限，与 wire.loads 的 16 MiB 合同一致。"""

RECORD_MANIFEST = 1
RECORD_SLOT = 2
RECORD_END = 0xEE

RECORD_HEADER_SIZE = 6
SLOT_ID_SIZE = 6

# 按旧规则极限推导的全局有限额度：
# 头 + 清单帧/负载上限 + 全部槽帧头与身份（H 上限）+ 全部槽负载（H*w <= 4MiB）+ END
MAX_ARCHIVE_BYTES = (
    HEADER_SIZE
    + RECORD_HEADER_SIZE
    + MAX_MANIFEST_BYTES
    + MAX_SHARDS * (RECORD_HEADER_SIZE + SLOT_ID_SIZE)
    + MAX_BYTES
    + RECORD_HEADER_SIZE
)
"""任何合法完整归档都不会超过的有限字节额度（约 22 MiB）。"""

_HEADER_STRUCT = struct.Struct(">8sBBHBBIIIIH")  # 32 字节，见模块文档布局表
_RECORD_FRAME = struct.Struct(">BBI")
_SLOT_ID = struct.Struct(">IH")

# 错误码 -> 中文原因（供诊断报告与文档引用）
ERROR_REASONS = {
    "bad_magic": "错头：公开头标识不是 b'STRFARCH'",
    "unsupported_version": "错头：归档版本不受支持",
    "bad_header": "错头：固定头字段（header_size/flags/reserved）非法",
    "truncated_header": "记录截断：32 字节固定头未读完",
    "truncated_record": "记录截断：某条记录的帧头或负载在读完前遇到 EOF",
    "length_out_of_range": "越界长度：记录长度或头部计数超出该类型/合法布局允许范围或有限额度",
    "layout_out_of_range": "越界长度：布局 k/m/w 超出旧规则限制",
    "layout_budget": "越界长度：条带数、槽数或已编码内容超出旧归档预算",
    "header_count_mismatch": "头部计数与按 payload_size/layout 推导的条带数不一致",
    "header_manifest_mismatch": "二进制头与内嵌旧清单的布局/长度/条带数不一致",
    "manifest_length_out_of_range": "越界长度：清单记录长度不在 1..16MiB",
    "bad_manifest": "清单记录无法按旧清单 JSON v1 严格合同解析",
    "duplicate_slot": "重复槽：同一 (条带号, 槽号) 坐标在归档中出现多次",
    "slot_coordinate_out_of_range": "槽身份越界：条带号或槽号不在头部声明范围内",
    "slot_record_out_of_order": "槽记录未按 (条带, 槽) 规范顺序排列",
    "bad_record_type": "记录类型非法或顺序错误",
    "bad_record_flags": "记录 flags 非零",
    "bad_end": "结束条件非法：缺少 END 或 END 帧字段错误",
    "trailing_bytes_after_end": "END 之后仍有字节，归档未在 END 处干净关闭",
    "unexpected_slot_record": "完整槽集合之后出现多余的槽记录",
    "incomplete_slot_record": "写归档时缺少槽记录或槽数据宽度不符",
    "payload_digest_mismatch": "全档负载摘要不一致：恢复出的有效负载与清单 payload_hash 不符",
    "recovery_failed": "有效槽不足或重建核对失败，无法按旧规则恢复完整负载",
    "invalid_archive": "归档内容非法",
    "receive_write_failed": "顺序接收写入失败（含晚到的磁盘/流错误）",
}


class ArchiveError(ValueError):
    """归档格式/接收错误；``code`` 是稳定的机器可读原因码。"""

    def __init__(self, code: str, message: str, **detail):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.detail = detail

    def reason(self) -> str:
        return ERROR_REASONS.get(self.code, self.message)


class ArchiveHeaderError(ArchiveError):
    pass


class ArchiveLengthError(ArchiveError):
    pass


class ArchiveDuplicateError(ArchiveError):
    pass


class ArchiveTruncationError(ArchiveError):
    pass


class ArchiveVerificationError(ArchiveError):
    pass


# ---------------------------------------------------------------------------
# 通用读取辅助
# ---------------------------------------------------------------------------

def _read_exact(stream, size: int, what: str, code: str = "truncated_record") -> bytes:
    if type(size) is not int or size < 0:
        raise ArchiveError("length_out_of_range", f"invalid read size {size!r} for {what}")
    chunks = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise ArchiveError(
                code,
                f"truncated {what}: expected {size} byte(s), got {size - remaining}",
                wanted=size,
                got=size - remaining,
            )
        if not isinstance(chunk, (bytes, bytearray)):
            raise ArchiveError("bad_record_type", f"{what}: stream returned non-bytes")
        chunks.append(bytes(chunk))
        remaining -= len(chunk)
    return b"".join(chunks)


@contextmanager
def binary_source(source):
    """把 bytes/路径/二进制流/字节块迭代器统一为可读二进制流。

    仅关闭自己打开的流；调用方提供的文件对象与迭代器不负责关闭。
    """
    if isinstance(source, (bytes, bytearray, memoryview)):
        yield io.BytesIO(bytes(source))
    elif isinstance(source, (str, os.PathLike)):
        with open(os.fspath(source), "rb") as handle:
            yield handle
    elif hasattr(source, "read"):
        yield source
    elif hasattr(source, "__iter__"):
        yield ChunkReader(source)
    else:
        raise TypeError("archive source must be bytes, a path-like, a binary file-like, or an iterable of bytes chunks")


class ChunkReader:
    """把 ``iterable[bytes]`` 适配成带 ``read(n)`` 的顺序二进制流。"""

    def __init__(self, chunks):
        self._iterator = iter(chunks)
        self._buffer = b""

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            parts = [self._buffer]
            self._buffer = b""
            for chunk in self._iterator:
                parts.append(bytes(chunk))
            return b"".join(parts)
        while len(self._buffer) < size:
            try:
                chunk = next(self._iterator)
            except StopIteration:
                break
            self._buffer += bytes(chunk)
        result, self._buffer = self._buffer[:size], self._buffer[size:]
        return result

    def close(self) -> None:
        self._buffer = b""


def archive_byte_quota(stripe_count: int, layout: Layout, manifest_length: int) -> int:
    """按合法布局与清单帧长度计算容纳完整归档所需的有限字节额度。"""
    slot_records = stripe_count * layout.slots
    return (
        HEADER_SIZE
        + RECORD_HEADER_SIZE
        + manifest_length
        + slot_records * (RECORD_HEADER_SIZE + SLOT_ID_SIZE + layout.width)
        + RECORD_HEADER_SIZE
    )


# ---------------------------------------------------------------------------
# 流式解码器：记录级校验，逐条纹产出，不累积槽负载
# ---------------------------------------------------------------------------

@dataclass
class HeaderInfo:
    magic: bytes
    version: int
    header_size: int
    flags: int
    layout: Layout
    stripe_count: int
    slot_count: int
    payload_size: int
    reserved: int
    quota: int = MAX_ARCHIVE_BYTES


class ArchiveDecoder:
    """顺序解码 SFARC 流。

    典型用法::

        dec = ArchiveDecoder(fh)
        header = dec.read_header()
        manifest = dec.read_manifest()
        for stripe_number, row in dec.iter_stripes():
            ...  # 仅当前条带的 slots 字典
        dec.read_end()
    """

    def __init__(self, stream):
        self.fh = stream
        self.used = 0
        self.quota = MAX_ARCHIVE_BYTES
        self.header: HeaderInfo | None = None
        self.manifest: Manifest | None = None
        self._seen: bytearray | None = None
        self.closed = False

    # -- 基础帧读取 ---------------------------------------------------------

    def _exact(self, size: int, what: str, code: str = "truncated_record") -> bytes:
        data = _read_exact(self.fh, size, what, code)
        self.used += len(data)
        return data

    def _ensure_quota(self, length: int) -> None:
        if self.used + length > self.quota:
            raise ArchiveError(
                "length_out_of_range",
                f"record length {length} would exceed finite archive quota {self.quota} "
                f"(consumed {self.used})",
                declared=length,
                quota=self.quota,
                consumed=self.used,
            )

    def _read_frame(self) -> tuple[int, int, int]:
        raw = self._exact(RECORD_HEADER_SIZE, "record frame header")
        rtype, flags, length = _RECORD_FRAME.unpack(raw)
        if flags != 0:
            raise ArchiveError("bad_record_flags", f"record type {rtype} has nonzero flags {flags}")
        return rtype, flags, length

    # -- 固定头 -------------------------------------------------------------

    def read_header(self) -> HeaderInfo:
        raw = self._exact(HEADER_SIZE, "archive header", code="truncated_header")
        try:
            magic, version, header_size, flags, data, parity, width, stripe_count, slot_count, payload_size, reserved = (
                _HEADER_STRUCT.unpack(raw)
            )
        except struct.error as exc:  # 理论上不会（长度固定）
            raise ArchiveError("bad_header", f"cannot unpack header: {exc}") from exc

        if magic != MAGIC:
            got = magic if isinstance(magic, bytes) else bytes(magic)
            raise ArchiveError(
                "bad_magic",
                f"bad archive header magic: expected {MAGIC!r}, got {got!r}",
                expected=MAGIC.hex(),
                got=got.hex(),
            )
        if version != ARCHIVE_VERSION:
            raise ArchiveError(
                "unsupported_version",
                f"unsupported archive version {version}: expected {ARCHIVE_VERSION}",
                version=version,
            )
        if header_size != HEADER_SIZE or flags != 0 or reserved != 0:
            raise ArchiveError(
                "bad_header",
                f"header invariants failed: header_size={header_size}, flags={flags}, reserved={reserved}",
            )
        try:
            layout = Layout(data, parity, width)
        except ValueError as exc:
            raise ArchiveError("layout_out_of_range", f"header layout out of range: {exc}") from exc

        try:
            expected_stripes = budget_check(payload_size, layout)
        except ValueError as exc:
            raise ArchiveError(
                "length_out_of_range",
                f"header length/count violates the old archive budget (越界长度): {exc}",
            ) from exc

        if stripe_count != expected_stripes:
            raise ArchiveError(
                "header_count_mismatch",
                f"header stripe_count={stripe_count} but payload_size={payload_size}, "
                f"layout={layout} imply {expected_stripes}",
                declared=stripe_count,
                expected=expected_stripes,
            )
        expected_slots = stripe_count * layout.slots
        if slot_count != expected_slots or slot_count > MAX_SHARDS:
            raise ArchiveError(
                "length_out_of_range",
                f"header slot_count={slot_count} is out of range: expected {expected_slots}, "
                f"limit {MAX_SHARDS}",
                declared=slot_count,
                expected=expected_slots,
            )
        if payload_size > MAX_BYTES:
            raise ArchiveError(
                "length_out_of_range",
                f"payload_size={payload_size} exceeds {MAX_BYTES}",
            )

        self.header = HeaderInfo(
            magic=magic,
            version=version,
            header_size=header_size,
            flags=flags,
            layout=layout,
            stripe_count=stripe_count,
            slot_count=slot_count,
            payload_size=payload_size,
            reserved=reserved,
        )
        self._seen = bytearray(slot_count)
        return self.header

    # -- 清单记录 -----------------------------------------------------------

    def read_manifest(self) -> Manifest:
        if self.header is None:
            raise ArchiveError("bad_record_order", "read_header() must precede read_manifest()")
        rtype, _flags, manifest_length = self._read_frame()
        if rtype != RECORD_MANIFEST:
            raise ArchiveError(
                "bad_record_type",
                f"first record after header must be MANIFEST(type={RECORD_MANIFEST}), got type {rtype}",
            )
        if not 1 <= manifest_length <= MAX_MANIFEST_BYTES:
            raise ArchiveError(
                "manifest_length_out_of_range",
                f"manifest record length {manifest_length} outside 1..{MAX_MANIFEST_BYTES}",
                declared=manifest_length,
                min=1,
                max=MAX_MANIFEST_BYTES,
            )
        self.quota = min(
            MAX_ARCHIVE_BYTES,
            archive_byte_quota(self.header.stripe_count, self.header.layout, manifest_length),
        )
        raw = self._exact(manifest_length, "manifest record payload")
        try:
            text = raw.decode("utf-8")
            manifest = wire.loads(text)
        except UnicodeDecodeError as exc:
            raise ArchiveError("bad_manifest", f"manifest is not valid UTF-8: {exc}") from exc
        except ValueError as exc:
            raise ArchiveError("bad_manifest", f"embedded manifest failed the old v1 contract: {exc}") from exc

        h = self.header
        if (
            manifest.layout != h.layout
            or manifest.size != h.payload_size
            or len(manifest.hashes) != h.stripe_count
        ):
            raise ArchiveError(
                "header_manifest_mismatch",
                f"header {h.layout}/{h.payload_size}/S={h.stripe_count} does not match "
                f"manifest {manifest.layout}/{manifest.size}/S={len(manifest.hashes)}",
            )
        self.manifest = manifest
        return manifest

    # -- 槽记录 -------------------------------------------------------------

    def iter_slot_records(self) -> Iterator[Stripe]:
        if self.header is None or self.manifest is None or self._seen is None:
            raise ArchiveError("bad_record_order", "read_header() and read_manifest() must run first")
        h = self.header
        layout = h.layout
        for ordinal in range(h.slot_count):
            rtype, _flags, length = self._read_frame()
            if rtype == RECORD_END:
                raise ArchiveError(
                    "truncated_record",
                    f"END record reached after {ordinal}/{h.slot_count} slot records; archive is incomplete",
                    expected_records=h.slot_count,
                    seen=ordinal,
                )
            if rtype != RECORD_SLOT:
                raise ArchiveError(
                    "bad_record_type",
                    f"expected SLOT record at ordinal {ordinal}, got record type {rtype}",
                    ordinal=ordinal,
                    type=rtype,
                )
            expected_length = SLOT_ID_SIZE + layout.width
            if length != expected_length:
                raise ArchiveError(
                    "length_out_of_range",
                    f"slot record length out of range: declared {length}, "
                    f"required {expected_length} (= 6 identity bytes + width {layout.width})",
                    declared=length,
                    expected=expected_length,
                    ordinal=ordinal,
                )
            self._ensure_quota(length)
            payload = self._exact(length, f"slot record ordinal {ordinal}")
            stripe_number, slot_number = _SLOT_ID.unpack(payload[:SLOT_ID_SIZE])
            data = payload[SLOT_ID_SIZE:]

            if stripe_number >= h.stripe_count or slot_number >= layout.slots:
                raise ArchiveError(
                    "slot_coordinate_out_of_range",
                    f"slot identity out of range: stripe={stripe_number} slot={slot_number} "
                    f"(allowed stripe 0..{h.stripe_count - 1}, slot 0..{layout.slots - 1})",
                    stripe=stripe_number,
                    slot=slot_number,
                )
            index = stripe_number * layout.slots + slot_number
            if self._seen[index]:
                raise ArchiveError(
                    "duplicate_slot",
                    f"duplicate slot coordinate: stripe {stripe_number} slot {slot_number}",
                    stripe=stripe_number,
                    slot=slot_number,
                )
            self._seen[index] = 1

            expected_number, expected_slot = divmod(ordinal, layout.slots)
            if (stripe_number, slot_number) != (expected_number, expected_slot):
                raise ArchiveError(
                    "slot_record_out_of_order",
                    f"slot records must follow canonical (stripe, slot) order: ordinal {ordinal} "
                    f"carries ({stripe_number},{slot_number}), expected ({expected_number},{expected_slot})",
                    actual=(stripe_number, slot_number),
                    expected=(expected_number, expected_slot),
                )
            yield Stripe(number=stripe_number, slot=slot_number, data=data)

    def iter_stripes(self) -> Iterator[tuple[int, dict[int, Stripe]]]:
        """按规范顺序逐条带产出 ``(stripe_number, {slot: Stripe})``。

        调用方处理完一条带后字典即可释放，工作内存限定为单条带。
        """
        per_stripe = self.header.layout.slots  # type: ignore[union-attr]
        row: dict[int, Stripe] = {}
        number = -1
        for shard in self.iter_slot_records():
            if not row:
                number = shard.number
            row[shard.slot] = shard
            if len(row) == per_stripe:
                yield number, row
                row = {}

    # -- 结束条件 -----------------------------------------------------------

    def read_end(self) -> None:
        rtype, _flags, length = self._read_frame()
        if rtype == RECORD_SLOT:
            expected_length = SLOT_ID_SIZE + self.header.layout.width  # type: ignore[union-attr]
            if length == expected_length:
                payload = self._exact(length, "extra slot record")
                stripe_number, slot_number = _SLOT_ID.unpack(payload[:SLOT_ID_SIZE])
                h = self.header
                assert h is not None and self._seen is not None
                if (
                    stripe_number < h.stripe_count
                    and slot_number < h.layout.slots
                    and self._seen[stripe_number * h.layout.slots + slot_number]
                ):
                    raise ArchiveError(
                        "duplicate_slot",
                        f"duplicate slot coordinate after complete slot set: "
                        f"stripe {stripe_number} slot {slot_number}",
                        stripe=stripe_number,
                        slot=slot_number,
                    )
            raise ArchiveError(
                "unexpected_slot_record",
                "unexpected SLOT record after the declared slot count; archive is not closed",
            )
        if rtype != RECORD_END:
            raise ArchiveError(
                "bad_end",
                f"expected END record type 0x{RECORD_END:02x}, got type {rtype}",
                type=rtype,
            )
        if length != 0:
            raise ArchiveError("bad_end", f"END record payload length must be 0, got {length}")
        tail = self.fh.read(1)
        if tail:
            raise ArchiveError(
                "trailing_bytes_after_end",
                f"{len(tail)}+ trailing byte(s) found after END record",
            )
        self.closed = True


# ---------------------------------------------------------------------------
# 内存中的归档对象与读写
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Archive:
    """完整解析后的自包含归档，可直接喂给旧版 ``recover/scrub`` 语义。"""

    manifest: Manifest
    shards: tuple[Stripe, ...]
    version: int = ARCHIVE_VERSION

    @property
    def layout(self) -> Layout:
        return self.manifest.layout

    def write(self, path: str | os.PathLike) -> None:
        write_archive(path, self.manifest, self.shards)


class ArchiveWriter:
    """顺序写入器：先写头与清单，再逐条写槽，最后 :meth:`close` 写 END。"""

    def __init__(self, stream, manifest: Manifest):
        self.fh = stream
        self.manifest = manifest
        layout = manifest.layout
        stripes = len(manifest.hashes)
        header = _HEADER_STRUCT.pack(
            MAGIC,
            ARCHIVE_VERSION,
            HEADER_SIZE,
            0,
            layout.data,
            layout.parity,
            layout.width,
            stripes,
            stripes * layout.slots,
            manifest.size,
            0,
        )
        self.fh.write(header)
        manifest_bytes = wire.dumps(manifest).encode("utf-8")
        if not 1 <= len(manifest_bytes) <= MAX_MANIFEST_BYTES:
            raise ArchiveError("manifest_length_out_of_range", "encoded manifest out of range")
        self.fh.write(_RECORD_FRAME.pack(RECORD_MANIFEST, 0, len(manifest_bytes)))
        self.fh.write(manifest_bytes)
        self._count = 0
        self._closed = False

    def write_shard(self, shard: Stripe) -> None:
        manifest = self.manifest
        layout = manifest.layout
        if (
            not isinstance(shard, Stripe)
            or type(shard.number) is not int
            or type(shard.slot) is not int
            or not 0 <= shard.number < len(manifest.hashes)
            or not 0 <= shard.slot < layout.slots
            or not isinstance(shard.data, bytes)
            or len(shard.data) != layout.width
        ):
            raise ArchiveError(
                "incomplete_slot_record",
                f"shard {getattr(shard, 'number', None)}/{getattr(shard, 'slot', None)} "
                f"is not a full-width legal slot record",
            )
        payload = _SLOT_ID.pack(shard.number, shard.slot) + shard.data
        self.fh.write(_RECORD_FRAME.pack(RECORD_SLOT, 0, len(payload)))
        self.fh.write(payload)
        self._count += 1

    def close(self) -> None:
        if self._closed:
            return
        expected = len(self.manifest.hashes) * self.manifest.layout.slots
        if self._count != expected:
            raise ArchiveError(
                "incomplete_slot_record",
                f"cannot close archive: wrote {self._count} slot records, expected {expected}",
            )
        self.fh.write(_RECORD_FRAME.pack(RECORD_END, 0, 0))
        self._closed = True

    def __enter__(self) -> "ArchiveWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.close()


def build_archive(manifest: Manifest, shards) -> bytes:
    """把旧清单与全部槽分片打包成一份完整 SFARC v1 字节串。

    坐标重复、越界或缺少定宽槽都会拒绝（与旧 ``collection.index`` 合同一致）。
    """
    # 复用旧的坐标收集/重复拒绝规则
    from .collection import index

    rows = index(manifest, tuple(shards))
    buffer = io.BytesIO()
    writer = ArchiveWriter(buffer, manifest)
    layout = manifest.layout
    for number, row in enumerate(rows):
        for slot in range(layout.slots):
            shard = row.get(slot)
            if shard is None or len(shard.data) != layout.width:
                raise ArchiveError(
                    "incomplete_slot_record",
                    f"archive must be self-contained: stripe {number} slot {slot} "
                    f"is missing or not {layout.width} bytes",
                )
            writer.write_shard(shard)
    writer.close()
    return buffer.getvalue()


# 面向不同命名习惯的别名
pack_archive = build_archive
pack = build_archive
dump_archive = build_archive
dumps_archive = build_archive
encode_archive = build_archive
dump = build_archive


def dumps_archive_bundle(bundle) -> bytes:
    """从旧 :class:`stripefoundry.bundle.Bundle` 直接生成归档字节。"""
    return build_archive(bundle.manifest, bundle.shards)


def write_archive(path: str | os.PathLike, manifest_or_data=None, shards=()) -> int:
    """把归档写入 ``path``（普通写，不做检查点原子替换），返回字节数。

    两种调用方式均支持::

        write_archive(path, manifest, shards)   # 由旧清单+槽打包
        write_archive(path, archive_bytes)     # 直接落盘已构造的归档字节
    """
    if isinstance(manifest_or_data, (bytes, bytearray, memoryview)):
        data = bytes(manifest_or_data)
    else:
        if manifest_or_data is None:
            raise TypeError("write_archive requires a Manifest (with shards) or archive bytes")
        data = build_archive(manifest_or_data, shards)
    with open(os.fspath(path), "wb") as handle:
        handle.write(data)
    return len(data)


def archive_from_payload(payload: bytes, layout: Layout) -> bytes:
    """便捷入口：按旧 ``encode`` 规则编码负载并打包为自包含归档。"""
    from .encoding import encode

    bundle = encode(payload, layout)
    return build_archive(bundle.manifest, bundle.shards)


def parse_archive(source) -> Archive:
    """完整解析一份 SFARC 归档（bytes / 路径 / 二进制流），返回旧语义对象。"""
    with binary_source(source) as fh:
        decoder = ArchiveDecoder(fh)
        decoder.read_header()
        manifest = decoder.read_manifest()
        shards = tuple(decoder.iter_slot_records())
        decoder.read_end()
    return Archive(manifest=manifest, shards=shards)


loads_archive = parse_archive
load_archive = parse_archive
read_archive = parse_archive
read_archive_file = parse_archive
decode_archive = parse_archive
unpack_archive = parse_archive
unpack = parse_archive
parse = parse_archive


@contextmanager
def open_archive(source):
    """打开一个顺序解码器并读完头与清单，yield ``ArchiveDecoder``。

    调用方随后迭代 ``dec.iter_stripes()`` 并调用 ``dec.read_end()``，
    以获得完全流式的接收处理。
    """
    with binary_source(source) as fh:
        decoder = ArchiveDecoder(fh)
        decoder.read_header()
        decoder.read_manifest()
        yield decoder


# ---------------------------------------------------------------------------
# 流式接收校验与单条带恢复
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class StripeCheck:
    number: int
    good: tuple[int, ...]
    missing: tuple[int, ...]
    corrupt: tuple[int, ...]
    recovered: bool


@dataclass(frozen=True)
class VerifyReport:
    ok: bool
    version: int
    size: int
    stripes: int
    slot_records: int
    closed: bool
    quota_bytes: int
    expected_hash: str
    payload_hash: str
    hash_ok: bool
    corrupt_slots: tuple[tuple[int, int], ...]
    stripe_checks: tuple[StripeCheck, ...]

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "version": self.version,
            "size": self.size,
            "stripes": self.stripes,
            "slot_records": self.slot_records,
            "closed": self.closed,
            "quota_bytes": self.quota_bytes,
            "expected_payload_hash": self.expected_hash,
            "computed_payload_hash": self.payload_hash,
            "hash_ok": self.hash_ok,
            "corrupt_slots": [list(coord) for coord in self.corrupt_slots],
            "stripes": [
                {
                    "number": check.number,
                    "good": list(check.good),
                    "missing": list(check.missing),
                    "corrupt": list(check.corrupt),
                    "recovered": check.recovered,
                }
                for check in self.stripe_checks
            ],
        }


def verify_fileobj(fh, *, want_payload: bool = False) -> tuple[VerifyReport, bytes | None]:
    """对已打开的二进制流执行完整接收校验（调用方负责定位）。

    数据通路逐条带恢复，峰值数据工作内存为单条带规模。
    """
    decoder = ArchiveDecoder(fh)
    header = decoder.read_header()
    manifest = decoder.read_manifest()

    hasher = hashlib.sha256()
    output = bytearray(manifest.size) if want_payload else None
    corrupt_slots: list[tuple[int, int]] = []
    stripe_checks: list[StripeCheck] = []
    recovered_stripes = 0

    for number, row in decoder.iter_stripes():
        hashes = manifest.hashes[number]
        # 复用旧评估与恢复：损坏/缺失槽按擦除处理，足够 k 个有效槽即可恢复
        from .assessment import assess

        status = assess(manifest.layout, hashes, row)
        blocks = recover_stripe(manifest, number, row, status)
        joined = b"".join(blocks)
        span = manifest.layout.span
        offset = number * span
        valid = min(max(manifest.size - offset, 0), span)
        piece = joined[:valid]  # 短尾只保留原负载有效长度，零填充不进摘要
        hasher.update(piece)
        if output is not None:
            output[offset:offset + valid] = piece
        recovered_stripes += 1
        for slot in status.corrupt:
            corrupt_slots.append((number, slot))
        stripe_checks.append(
            StripeCheck(
                number=number,
                good=status.good,
                missing=status.missing,
                corrupt=status.corrupt,
                recovered=True,
            )
        )

    decoder.read_end()
    computed = hasher.hexdigest()
    hash_ok = computed == manifest.payload_hash
    if not hash_ok:
        raise ArchiveVerificationError(
            "payload_digest_mismatch",
            f"full payload digest mismatch after recovering {recovered_stripes} stripe(s): "
            f"computed {computed}, manifest expects {manifest.payload_hash}",
            computed=computed,
            expected=manifest.payload_hash,
        )

    payload = bytes(output) if output is not None else None
    if payload is not None and fingerprint(payload) != manifest.payload_hash:
        raise ArchiveVerificationError(
            "payload_digest_mismatch", "recovered payload failed the full-archive digest"
        )

    report = VerifyReport(
        ok=True,
        version=header.version,
        size=manifest.size,
        stripes=len(manifest.hashes),
        slot_records=header.slot_count,
        closed=decoder.closed,
        quota_bytes=decoder.quota,
        expected_hash=manifest.payload_hash,
        payload_hash=computed,
        hash_ok=True,
        corrupt_slots=tuple(corrupt_slots),
        stripe_checks=tuple(stripe_checks),
    )
    return report, payload


def verify_archive(source) -> VerifyReport:
    """完整校验一份归档（bytes/路径/流）：结构关闭 + 逐槽身份 + 全档摘要。"""
    with binary_source(source) as fh:
        report, _payload = verify_fileobj(fh)
    return report


def recover_archive(source) -> bytes:
    """流式接收并恢复完整原负载；结构/恢复/摘要任一失败即抛出。"""
    with binary_source(source) as fh:
        _report, payload = verify_fileobj(fh, want_payload=True)
    assert payload is not None
    return payload


def read_archive_range(source, start: int, stop: int) -> bytes:
    """按旧 ``read_range`` 半开区间语义，只恢复与区间相交的条带。"""
    if type(start) is not int or type(stop) is not int or not 0 <= start <= stop:
        raise ValueError("invalid byte range")
    with binary_source(source) as fh:
        decoder = ArchiveDecoder(fh)
        decoder.read_header()
        manifest = decoder.read_manifest()
        if stop > manifest.size:
            raise ValueError("invalid byte range")
        if start == stop:
            return b""
        span = manifest.layout.span
        first = start // span
        last = (stop - 1) // span
        parts: list[bytes] = []
        for number, row in decoder.iter_stripes():
            if first <= number <= last:
                blocks = recover_stripe(manifest, number, row)
                joined = b"".join(blocks)
                lo = max(start - number * span, 0)
                hi = min(stop - number * span, span)
                parts.append(joined[lo:hi])
        decoder.read_end()
    return b"".join(parts)


def diagnose_archive(data) -> dict:
    """对一份（通常是良性样本及其变异的）归档给出结构化失败原因报告。

    返回 JSON 安全字典：成功时 ``ok=True, code='verified'``；失败时
    ``ok=False`` 且 ``code`` 为稳定原因码、``reason`` 为中文原因。
    """
    try:
        report = verify_archive(data)
    except ArchiveError as exc:
        return {
            "ok": False,
            "code": exc.code,
            "reason": exc.reason(),
            "message": exc.message,
            "detail": _json_safe(exc.detail),
        }
    except Unrecoverable as exc:
        return {
            "ok": False,
            "code": "recovery_failed",
            "reason": ERROR_REASONS["recovery_failed"],
            "message": str(exc),
            "detail": {},
        }
    except ValueError as exc:
        return {
            "ok": False,
            "code": "invalid_archive",
            "reason": ERROR_REASONS["invalid_archive"],
            "message": str(exc),
            "detail": {},
        }
    return {
        "ok": True,
        "code": "verified",
        "reason": "归档结构合法、END 已关闭，逐槽身份恢复与全档负载摘要均通过",
        "report": report.to_dict(),
    }


inspect_archive = diagnose_archive
receive_archive = verify_archive
"""接收端入口别名：完整校验一份归档并返回 :class:`VerifyReport`。"""


def _json_safe(value):
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return value
