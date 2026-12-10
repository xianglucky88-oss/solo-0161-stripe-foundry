"""按检查点逻辑位置接收、校验并原子替换自包含归档。

位置模型
========

``location`` 是读者按检查点位置打开的逻辑路径（当前确认归档所在的普通文件
路径，例如 ``/var/checkpoints/job-42/current.arc``）。一次替换的存储过程：

1. 把来源（bytes / 源文件路径 / 二进制流）顺序落到同目录临时文件，
   写入字节数受 :data:`stripefoundry.archive.MAX_ARCHIVE_BYTES` 额度约束；
2. 对临时文件跑完整接收校验（结构、END 关闭、逐槽身份恢复、全档摘要）；
3. 校验通过后保留旧档 inode（优先硬链接备份，不额外占数据块；不支持时
   原子改名到备份名），再用 ``os.replace`` 把新档原子放到 ``location``；
4. 用**全新打开的读者**在最终路径上再跑一次完整验证，这是替换成功的唯一
   判定；失败则把旧档原子换回 ``location`` 并报告失败。

因此：

* 任何时刻按 ``location`` 打开的读者只能看到一份完整的旧档或完整新档，
  格式错误、布局预算越界或晚到写入失败都不会暴露半份新档；
* 校验/替换/新读者确认失败后，同一逻辑位置仍是上一次确认的完整检查点；
* 替换期间目录中同时存在完整旧档与完整新档（硬链接备份不复制数据块，
  改名备份不产生额外副本），2 份归档的存储预算即可容纳；
* :class:`CheckpointReader` 在打开时持有文件句柄并固定到当时的 inode，
  之后即使路径被原子替换，已打开读者仍读完其打开时的完整版本。
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import BinaryIO, Iterator

from .archive import (
    MAX_ARCHIVE_BYTES,
    ArchiveDecoder,
    ArchiveError,
    ChunkReader,
    VerifyReport,
    verify_fileobj,
    verify_archive,
)
from .manifest import Manifest
from .stripe import Stripe
from .selection import Unrecoverable

_COPY_CHUNK = 64 * 1024


class CheckpointNotFoundError(FileNotFoundError):
    """逻辑位置上还没有任何已确认的检查点。"""


class CheckpointPublishError(ArchiveError):
    """接收/校验/替换/确认任一阶段失败；``stage`` 标明失败阶段。"""

    def __init__(self, stage: str, message: str, *, code: str | None = None,
                 rolled_back: bool = False, result: "PublishResult | None" = None):
        super().__init__(code or stage, message)
        self.stage = stage
        self.rolled_back = rolled_back
        self.result = result


@dataclass(frozen=True)
class PublishResult:
    """一次替换的可观察结果（``try_publish_checkpoint`` 不抛异常时返回）。"""

    ok: bool
    location: str
    committed: bool = False
    rolled_back: bool = False
    code: str | None = None
    reason: str | None = None
    archive_bytes: int | None = None
    report: dict | None = None

    def raise_if_failed(self) -> "PublishResult":
        if not self.ok:
            raise CheckpointPublishError(
                self.code or "publish_failed", self.reason or "checkpoint publish failed",
                code=self.code, rolled_back=self.rolled_back, result=self,
            )
        return self


def _quiet_unlink(path: str | None) -> None:
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def _quiet_replace(src: str, dst: str) -> bool:
    try:
        os.replace(src, dst)
        return True
    except OSError:
        return False


def _fsync_directory(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _spool_source(source, staging: str) -> int:
    """把来源顺序写入临时文件并强制有限字节额度；返回写入字节数。"""
    written = 0
    with open(staging, "wb") as out:
        if isinstance(source, (bytes, bytearray, memoryview)):
            data = bytes(source)
            if len(data) > MAX_ARCHIVE_BYTES:
                raise ArchiveError(
                    "length_out_of_range",
                    f"archive of {len(data)} bytes exceeds finite quota {MAX_ARCHIVE_BYTES}",
                    declared=len(data),
                    quota=MAX_ARCHIVE_BYTES,
                )
            out.write(data)
            written = len(data)
        elif isinstance(source, (str, os.PathLike)):
            with open(os.fspath(source), "rb") as incoming:
                written = _copy_capped(incoming, out)
        elif hasattr(source, "read"):
            written = _copy_capped(source, out)
        elif hasattr(source, "__iter__"):
            written = _copy_capped(ChunkReader(source), out)
        else:
            raise TypeError("source must be bytes, a path-like, a binary file-like, "
                            "or an iterable of bytes chunks")
        out.flush()
        try:
            os.fsync(out.fileno())
        except OSError:
            pass
    return written


def _copy_capped(incoming: BinaryIO, out) -> int:
    written = 0
    while True:
        chunk = incoming.read(_COPY_CHUNK)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise ArchiveError("receive_write_failed", "source stream returned non-bytes")
        written += len(chunk)
        if written > MAX_ARCHIVE_BYTES:
            raise ArchiveError(
                "length_out_of_range",
                f"incoming archive exceeds finite byte quota {MAX_ARCHIVE_BYTES}",
                quota=MAX_ARCHIVE_BYTES,
            )
        out.write(chunk)
    return written


class CheckpointReader:
    """按检查点位置打开的读取接口；打开瞬间固定一个完整版本。

    持有的文件句柄固定在打开时的 inode 上，路径之后被原子替换也不影响
    本读者：所有读取都在同一句柄上从头顺序扫描该版本。
    """

    def __init__(self, location: str | os.PathLike):
        self.location = os.fspath(location)
        if not os.path.exists(self.location):
            raise CheckpointNotFoundError(f"no confirmed checkpoint at {self.location!r}")
        self._fh = open(self.location, "rb")
        try:
            decoder = ArchiveDecoder(self._fh)
            self._header = decoder.read_header()
            self.manifest: Manifest = decoder.read_manifest()
            self.version = self._header.version
        except BaseException:
            self._fh.close()
            raise

    # -- 基本属性 -----------------------------------------------------------

    @property
    def size(self) -> int:
        return self.manifest.size

    @property
    def stripes(self) -> int:
        return len(self.manifest.hashes)

    def close(self) -> None:
        try:
            self._fh.close()
        except OSError:
            pass

    def __enter__(self) -> "CheckpointReader":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- 旧清单及槽语义 -----------------------------------------------------

    def shards(self) -> Iterator[Stripe]:
        """顺序产出打开版本的全部 :class:`Stripe`（可直接喂旧 ``recover``）。"""
        self._fh.seek(0)
        decoder = ArchiveDecoder(self._fh)
        decoder.read_header()
        decoder.read_manifest()
        yield from decoder.iter_slot_records()
        decoder.read_end()

    def archive(self):
        """返回该版本的完整 :class:`stripefoundry.archive.Archive` 对象。"""
        from .archive import Archive

        self._fh.seek(0)
        decoder = ArchiveDecoder(self._fh)
        decoder.read_header()
        manifest = decoder.read_manifest()
        shards = tuple(decoder.iter_slot_records())
        decoder.read_end()
        return Archive(manifest=manifest, shards=shards, version=self.version)

    # -- 新格式的流式读取与校验 ---------------------------------------------

    def verify(self) -> VerifyReport:
        """对打开时的完整版本做结构 + 逐槽身份恢复 + 全档摘要校验。"""
        self._fh.seek(0)
        report, _payload = verify_fileobj(self._fh)
        return report

    def read(self) -> bytes:
        """流式恢复并返回打开版本的完整原负载（单条带工作内存）。"""
        self._fh.seek(0)
        _report, payload = verify_fileobj(self._fh, want_payload=True)
        assert payload is not None
        return payload

    def read_range(self, start: int, stop: int) -> bytes:
        """按半开字节区间读取，只恢复相交条带（语义同旧 ``read_range``）。"""
        from .archive import read_archive_range

        self._fh.seek(0)
        return read_archive_range(self._fh, start, stop)

    def diagnose(self) -> dict:
        """对当前打开版本给出诊断报告（正常时 ok=True）。"""
        self._fh.seek(0)
        try:
            report = self.verify()
        except ArchiveError as exc:
            return {
                "ok": False,
                "code": exc.code,
                "reason": exc.reason(),
                "message": exc.message,
            }
        except Unrecoverable as exc:
            return {"ok": False, "code": "recovery_failed", "reason": str(exc)}
        return {"ok": True, "code": "verified", "report": report.to_dict()}


def open_checkpoint(location: str | os.PathLike) -> CheckpointReader:
    """按检查点位置打开读取接口；返回的读者固定打开时的完整版本。"""
    return CheckpointReader(location)


def read_checkpoint(location: str | os.PathLike) -> bytes:
    """打开位置上的已确认检查点并恢复完整负载。"""
    with open_checkpoint(location) as reader:
        return reader.read()


# ---------------------------------------------------------------------------
# 原子接收替换
# ---------------------------------------------------------------------------

def publish_checkpoint(location: str | os.PathLike, source) -> PublishResult:
    """接收一份自包含归档并原子替换 ``location`` 处的上一次确认检查点。

    失败时抛出 :class:`CheckpointPublishError`，且 ``location`` 仍可通过
    :func:`open_checkpoint` 读到上一次确认的完整检查点。
    """
    location = os.fspath(location)
    parent = os.path.dirname(os.path.abspath(location)) or "."
    os.makedirs(parent, exist_ok=True)
    token = uuid.uuid4().hex
    base = os.path.basename(location) or "checkpoint"
    staging = os.path.join(parent, f".{base}.stage-{os.getpid()}-{token}.tmp")
    backup = os.path.join(parent, f".{base}.bak-{os.getpid()}-{token}.tmp")
    old_present = os.path.lexists(location)
    backup_kind: str | None = None  # "link" | "rename"
    size: int | None = None
    report: VerifyReport | None = None
    try:
        # 阶段 1：顺序接收落临时文件（有限额度）
        try:
            size = _spool_source(source, staging)
        except ArchiveError as exc:
            raise CheckpointPublishError(
                "receive", f"接收失败，新档从未发布到 {location}: {exc}",
                code=exc.code,
            ) from exc
        except OSError as exc:
            raise CheckpointPublishError(
                "receive", f"顺序接收写入失败（晚到写入错误），旧检查点保持不变: {exc}",
                code="receive_write_failed",
            ) from exc

        # 阶段 2：在临时文件上完整校验（不触碰逻辑位置）
        try:
            report = verify_archive(staging)
        except ArchiveError as exc:
            raise CheckpointPublishError(
                "verify", f"校验失败，拒绝公开新档，{location} 仍为上一次确认版本: {exc}",
                code=exc.code,
            ) from exc
        except Unrecoverable as exc:
            raise CheckpointPublishError(
                "verify", f"归档结构合法但有效槽不足，无法按旧规则恢复完整负载: {exc}",
                code="recovery_failed",
            ) from exc
        except ValueError as exc:
            raise CheckpointPublishError(
                "verify", f"校验失败: {exc}", code="invalid_archive"
            ) from exc

        # 阶段 3：保留旧档（硬链接优先，零额外数据块；失败则原子改名）
        if old_present:
            try:
                os.link(location, backup)
                backup_kind = "link"
            except OSError:
                try:
                    os.rename(location, backup)
                    backup_kind = "rename"
                except OSError as exc:
                    raise CheckpointPublishError(
                        "replace", f"无法为旧检查点建立回滚副本，中止替换: {exc}",
                        code="backup_failed",
                    ) from exc

        # 阶段 4：原子切换逻辑位置（读者只会看到完整旧档或完整新档）
        try:
            os.replace(staging, location)
        except OSError as exc:
            rolled_back = False
            if backup_kind == "rename":
                rolled_back = _quiet_replace(backup, location)
            raise CheckpointPublishError(
                "replace", f"原子替换失败，{location} 仍指向旧检查点: {exc}",
                code="replace_failed", rolled_back=rolled_back,
            ) from exc
        _fsync_directory(parent)

        # 阶段 5：以全新读者在最终路径上确认完整且已验证的新档。
        # 任何确认异常都按“替换失败”处理并回滚到上一次确认版本。
        try:
            reader = CheckpointReader(location)
            try:
                confirmed = reader.verify()
            finally:
                reader.close()
            if not confirmed.ok or not confirmed.hash_ok or not confirmed.closed:
                raise ArchiveError(
                    "confirm_failed", "新读者确认报告未通过 closed/hash 闸门"
                )
        except Exception as exc:
            rollback = False
            if old_present and backup_kind is not None:
                rollback = _quiet_replace(backup, location)
                if rollback:
                    _fsync_directory(parent)
            code = getattr(exc, "code", None) or "confirm_failed"
            raise CheckpointPublishError(
                "confirm",
                f"新读者无法打开并验证新档，已回滚到上一次确认检查点（回滚={rollback}）: {exc}",
                code=code if isinstance(code, str) else "confirm_failed",
                rolled_back=rollback,
            ) from exc

        # 成功：移除旧档备份名（硬链接不影响任何已打开读者持有的旧 inode）
        if old_present and backup_kind is not None:
            _quiet_unlink(backup)
        return PublishResult(
            ok=True,
            location=location,
            committed=True,
            archive_bytes=size,
            report=report.to_dict() if report is not None else None,
        )
    finally:
        _quiet_unlink(staging)
        # 备份路径在成功路径已显式删除；回滚路径已被 os.replace 消费；
        # 其余失败情形下若备份仍在（如硬链接备份后替换前异常），清理之，
        # 旧档本身仍完整位于 location（link 方式）或已在上面回滚。
        if os.path.exists(backup):
            _quiet_unlink(backup)


def try_publish_checkpoint(location: str | os.PathLike, source) -> PublishResult:
    """同 :func:`publish_checkpoint`，但把失败封装为 :class:`PublishResult`。"""
    try:
        return publish_checkpoint(location, source)
    except CheckpointPublishError as exc:
        return PublishResult(
            ok=False,
            location=os.fspath(location),
            committed=False,
            rolled_back=exc.rolled_back,
            code=exc.code,
            reason=str(exc),
        )


# 语义别名：接收即替换、安装、提交
receive_checkpoint = publish_checkpoint
replace_checkpoint = publish_checkpoint
install_checkpoint = publish_checkpoint
commit_checkpoint = publish_checkpoint
store_checkpoint = publish_checkpoint
receive = publish_checkpoint
replace = publish_checkpoint


class CheckpointStore:
    """绑定一个检查点逻辑位置的存储句柄。"""

    def __init__(self, location: str | os.PathLike):
        self.location = os.fspath(location)

    @property
    def path(self) -> str:
        return self.location

    def exists(self) -> bool:
        return os.path.exists(self.location)

    def open_reader(self) -> CheckpointReader:
        return open_checkpoint(self.location)

    reader = open_reader

    def read(self) -> bytes:
        return read_checkpoint(self.location)

    def publish(self, source) -> PublishResult:
        return publish_checkpoint(self.location, source)

    def receive(self, source) -> PublishResult:
        return publish_checkpoint(self.location, source)

    def replace(self, source) -> PublishResult:
        return publish_checkpoint(self.location, source)

    def try_publish(self, source) -> PublishResult:
        return try_publish_checkpoint(self.location, source)

    def diagnose(self) -> dict:
        return self.open_reader().diagnose()


Checkpoint = CheckpointStore
CheckpointLocation = CheckpointStore
CheckpointStoreLocation = CheckpointStore
