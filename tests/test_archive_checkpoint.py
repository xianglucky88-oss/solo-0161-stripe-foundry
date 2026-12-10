"""SFARC 归档格式与检查点原子替换的回归测试（仅标准库）。

可直接运行：``python3 -B tests/test_archive_checkpoint.py``
也兼容 pytest（函数名以 ``test_`` 开头）。
"""

import os
import sys
import tempfile
import tracemalloc

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import stripefoundry as sf  # noqa: E402
from stripefoundry import Layout, Stripe, encode, recover  # noqa: E402
from stripefoundry.archive import (  # noqa: E402
    ARCHIVE_VERSION,
    HEADER_SIZE,
    MAGIC,
    RECORD_END,
    RECORD_HEADER_SIZE,
    RECORD_SLOT,
    SLOT_ID_SIZE,
    ArchiveError,
    ArchiveWriter,
    build_archive,
    diagnose_archive,
    parse_archive,
    read_archive_range,
    recover_archive,
    verify_archive,
)
from stripefoundry.checkpoint import (  # noqa: E402
    CheckpointPublishError,
    CheckpointStore,
    open_checkpoint,
    publish_checkpoint,
    try_publish_checkpoint,
)

LAYOUT = Layout(3, 2, 8)
PAYLOAD = bytes(range(73))


def _archive(payload=PAYLOAD, layout=LAYOUT, mutate_shards=None):
    bundle = encode(payload, layout)
    shards = bundle.shards if mutate_shards is None else mutate_shards(bundle)
    return build_archive(bundle.manifest, shards), bundle


def _slot0_offset(archive, manifest):
    manifest_len = len(sf.dumps(manifest).encode("utf-8"))
    return HEADER_SIZE + RECORD_HEADER_SIZE + manifest_len


# ---------------------------------------------------------------------------
# 格式合同与互相读写
# ---------------------------------------------------------------------------

def test_constants_and_header_size():
    assert MAGIC == b"STRFARCH"
    assert ARCHIVE_VERSION == 1
    assert HEADER_SIZE == 32
    assert RECORD_HEADER_SIZE == 6
    assert SLOT_ID_SIZE == 6
    assert RECORD_END == 0xEE
    assert len(MAGIC) == 8


def test_roundtrip_small_payload():
    archive, bundle = _archive()
    assert archive[:8] == MAGIC
    assert archive[8] == ARCHIVE_VERSION
    assert recover_archive(archive) == PAYLOAD
    report = verify_archive(archive)
    assert report.ok and report.closed and report.hash_ok
    assert report.stripes == 4 and report.slot_records == 20
    parsed = parse_archive(archive)
    assert parsed.manifest == bundle.manifest
    assert len(parsed.shards) == 20
    # 旧清单 + 旧槽语义直接可读
    assert recover(parsed.manifest, parsed.shards) == PAYLOAD


def test_roundtrip_empty_payload():
    archive = sf.archive_from_payload(b"", LAYOUT)
    report = verify_archive(archive)
    assert report.stripes == 0 and report.slot_records == 0 and report.closed
    assert recover_archive(archive) == b""
    assert recover(parse_archive(archive).manifest, ()) == b""


def test_max_width_65536():
    payload = b"x" * 100
    archive = sf.archive_from_payload(payload, Layout(1, 1, 65536))
    assert recover_archive(archive) == payload


def test_range_matches_old_semantics():
    archive, _ = _archive()
    assert read_archive_range(archive, 17, 35) == PAYLOAD[17:35]
    assert read_archive_range(archive, 24, 25) == PAYLOAD[24:25]
    assert read_archive_range(archive, 0, 0) == b""


def test_streaming_writer_matches_builder():
    bundle = encode(PAYLOAD, LAYOUT)
    buf = __import__("io").BytesIO()
    with ArchiveWriter(buf, bundle.manifest) as writer:
        for shard in bundle.shards:
            writer.write_shard(shard)
    assert buf.getvalue() == build_archive(bundle.manifest, bundle.shards)


def test_archive_from_path_source():
    archive, _ = _archive()
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "a.arc")
        with open(path, "wb") as fh:
            fh.write(archive)
        assert recover_archive(path) == PAYLOAD
        assert parse_archive(path).manifest.size == 73


def test_chunk_iterable_source():
    archive, _ = _archive()
    chunks = [archive[i:i + 37] for i in range(0, len(archive), 37)]
    assert recover_archive(iter(chunks)) == PAYLOAD
    with tempfile.TemporaryDirectory() as td:
        location = os.path.join(td, "chunk.arc")
        result = publish_checkpoint(location, iter(chunks))
        assert result.ok
        assert open_checkpoint(location).read() == PAYLOAD


# ---------------------------------------------------------------------------
# 四类坏样本：分别报告原因
# ---------------------------------------------------------------------------

def test_bad_magic_reason():
    archive, bundle = _archive()
    bad = b"BADMAGIC" + archive[8:]
    report = diagnose_archive(bad)
    assert report["ok"] is False and report["code"] == "bad_magic"
    assert "头标识" in report["reason"]
    try:
        verify_archive(bad)
        raise AssertionError("expected ArchiveError")
    except ArchiveError as exc:
        assert exc.code == "bad_magic" and "magic" in str(exc)


def test_unsupported_version_is_header_error():
    archive, _ = _archive()
    bad = archive[:8] + bytes([2]) + archive[9:]
    assert diagnose_archive(bad)["code"] == "unsupported_version"


def test_out_of_range_record_length_reason():
    archive, bundle = _archive()
    off = _slot0_offset(archive, bundle.manifest)
    mutated = bytearray(archive)
    mutated[off + 2:off + 6] = (0xFFFFFFFF).to_bytes(4, "big")
    report = diagnose_archive(bytes(mutated))
    assert report["code"] == "length_out_of_range"
    assert "越界长度" in report["reason"]


def test_slot_length_mismatch_is_out_of_range():
    archive, bundle = _archive()
    off = _slot0_offset(archive, bundle.manifest)
    mutated = bytearray(archive)
    # 槽记录帧长度改成 21（合法值为 6+8=14）
    mutated[off + 2:off + 6] = (21).to_bytes(4, "big")
    report = diagnose_archive(bytes(mutated))
    assert report["code"] == "length_out_of_range"


def test_header_budget_violation_rejected():
    archive, _ = _archive()
    mutated = bytearray(archive)
    mutated[12] = 1
    mutated[13] = 1
    mutated[14:18] = (65536).to_bytes(4, "big")
    mutated[18:22] = (8192).to_bytes(4, "big")
    mutated[22:26] = (16384).to_bytes(4, "big")
    mutated[26:30] = (4 * 1024 * 1024).to_bytes(4, "big")
    report = diagnose_archive(bytes(mutated))
    assert report["code"] == "length_out_of_range"


def test_duplicate_slot_inserted_reason():
    archive, bundle = _archive()
    off = _slot0_offset(archive, bundle.manifest)
    rec_len = RECORD_HEADER_SIZE + SLOT_ID_SIZE + LAYOUT.width
    duplicated = (
        archive[:off + rec_len]
        + archive[off:off + rec_len]
        + archive[off + rec_len:]
    )
    report = diagnose_archive(duplicated)
    assert report["code"] == "duplicate_slot"
    assert "重复槽" in report["reason"]
    assert report["detail"]["stripe"] == 0 and report["detail"]["slot"] == 0


def test_duplicate_slot_appended_before_end():
    archive, bundle = _archive()
    off = _slot0_offset(archive, bundle.manifest)
    rec_len = RECORD_HEADER_SIZE + SLOT_ID_SIZE + LAYOUT.width
    duplicated = archive[:-RECORD_HEADER_SIZE] + archive[off:off + rec_len] + archive[-RECORD_HEADER_SIZE:]
    assert diagnose_archive(duplicated)["code"] == "duplicate_slot"


def test_truncation_every_cut_reports():
    archive, bundle = _archive()
    cuts = [0, 1, 7, 8, HEADER_SIZE - 1, HEADER_SIZE, 40,
            _slot0_offset(archive, bundle.manifest) + 3,
            len(archive) - 1, len(archive) - 7, len(archive) - RECORD_HEADER_SIZE]
    for cut in cuts:
        if cut < 0:
            continue
        report = diagnose_archive(archive[:cut])
        assert report["ok"] is False, f"cut {cut} unexpectedly accepted"
        assert report["code"] in ("truncated_header", "truncated_record"), (cut, report["code"])


def test_trailing_bytes_after_end_rejected():
    archive, _ = _archive()
    report = diagnose_archive(archive + b"\x00")
    assert report["code"] == "trailing_bytes_after_end"


# ---------------------------------------------------------------------------
# 损坏槽仍按旧规则恢复
# ---------------------------------------------------------------------------

def _corrupt_one(bundle, coord=(0, 1), byte=b"!"):
    n, s = coord

    def mutate(b):
        return tuple(
            Stripe(x.number, x.slot, byte * LAYOUT.width)
            if (x.number, x.slot) == (n, s) else x
            for x in b.shards
        )

    return build_archive(bundle.manifest, mutate(bundle))


def test_corrupt_data_slot_recovers_with_report():
    bundle = encode(PAYLOAD, LAYOUT)
    archive = _corrupt_one(bundle, (0, 1))
    report = verify_archive(archive)
    assert report.ok and report.hash_ok
    assert report.corrupt_slots == ((0, 1),)
    assert recover_archive(archive) == PAYLOAD


def test_corrupt_parity_slot_recovers():
    bundle = encode(PAYLOAD, LAYOUT)
    archive = _corrupt_one(bundle, (0, 4))
    assert verify_archive(archive).corrupt_slots == ((0, 4),)
    assert recover_archive(archive) == PAYLOAD


def test_beyond_redundancy_fails():
    bundle = encode(PAYLOAD, LAYOUT)

    def mutate(b):
        return tuple(
            Stripe(x.number, x.slot, b"#" * LAYOUT.width)
            if x.number == 0 and x.slot in (0, 1, 2) else x
            for x in b.shards
        )

    archive = build_archive(bundle.manifest, mutate(bundle))
    report = diagnose_archive(archive)
    assert report["code"] == "recovery_failed"
    try:
        recover_archive(archive)
        raise AssertionError("expected Unrecoverable")
    except sf.Unrecoverable:
        pass


def test_writer_rejects_duplicate_coordinate():
    bundle = encode(PAYLOAD, LAYOUT)
    dup_shards = bundle.shards + bundle.shards[:1]
    try:
        build_archive(bundle.manifest, dup_shards)
        raise AssertionError("duplicate write must fail")
    except ValueError as exc:
        assert "duplicate shard coordinate" in str(exc)


# ---------------------------------------------------------------------------
# 检查点位置存储：原子替换、快照、失败保留旧档
# ---------------------------------------------------------------------------

def test_store_replace_snapshot_and_failure_rollback_semantics():
    with tempfile.TemporaryDirectory() as td:
        location = os.path.join(td, "ckpt.arc")
        old_payload = b"old-checkpoint-" * 20
        old_arc, _ = _archive(old_payload, LAYOUT)
        result = publish_checkpoint(location, old_arc)
        assert result.ok and result.committed and result.archive_bytes == len(old_arc)

        pinned = open_checkpoint(location)
        assert pinned.read() == old_payload

        new_payload = bytes((i * 11 + 1) & 0xFF for i in range(100))
        bundle = encode(new_payload, LAYOUT)
        damaged = tuple(
            Stripe(x.number, x.slot, b"?" * LAYOUT.width)
            if (x.number, x.slot) == (2, 0) else x
            for x in bundle.shards
        )
        new_arc = build_archive(bundle.manifest, damaged)
        result = publish_checkpoint(location, new_arc)
        assert result.ok and result.report["corrupt_slots"] == [[2, 0]]

        # 替换前打开的读者读完旧版本
        assert pinned.read() == old_payload
        pinned.close()

        # 新读者打开最终路径，读到已验证新档（含损坏槽恢复）
        reader = open_checkpoint(location)
        assert reader.read() == new_payload
        assert recover(reader.manifest, reader.shards()) == new_payload
        reader.close()

        # 坏头发布失败：位置仍是上一次确认的新档
        bad = b"NOPE" + new_arc[4:]
        failed = try_publish_checkpoint(location, bad)
        assert not failed.ok and failed.code == "bad_magic"
        assert open_checkpoint(location).read() == new_payload

        # 不可恢复发布失败：位置不变
        dead = tuple(
            Stripe(x.number, x.slot, b"z" * LAYOUT.width)
            if x.number == 1 and x.slot in (0, 1, 2) else x
            for x in bundle.shards
        )
        dead_arc = build_archive(bundle.manifest, dead)
        failed = try_publish_checkpoint(location, dead_arc)
        assert not failed.ok and failed.code == "recovery_failed"
        assert open_checkpoint(location).read() == new_payload

        # 失败后没有临时文件残留
        leftovers = [n for n in os.listdir(td) if n.startswith(".ckpt.")]
        assert leftovers == []


def test_failing_stream_does_not_touch_current():
    with tempfile.TemporaryDirectory() as td:
        location = os.path.join(td, "ckpt.arc")
        old_arc, _ = _archive(b"stable" * 10, LAYOUT)
        publish_checkpoint(location, old_arc)

        class Boom:
            def read(self, size=-1):
                raise OSError("late write failure")

        result = try_publish_checkpoint(location, Boom())
        assert not result.ok and result.code == "receive_write_failed"
        assert open_checkpoint(location).read() == b"stable" * 10


def test_missing_location_raises_not_found():
    with tempfile.TemporaryDirectory() as td:
        reader = CheckpointStore(os.path.join(td, "absent.arc"))
        assert reader.exists() is False
        try:
            open_checkpoint(os.path.join(td, "absent.arc"))
            raise AssertionError("expected CheckpointNotFoundError")
        except sf.checkpoint.CheckpointNotFoundError:
            pass


def test_adopt_external_plain_file_and_backup_cleanup():
    with tempfile.TemporaryDirectory() as td:
        location = os.path.join(td, "plain.arc")
        arc, _ = _archive(b"external-old" * 5, LAYOUT)
        with open(location, "wb") as fh:  # 调用方直接放置的旧档
            fh.write(arc)
        new_arc, _ = _archive(b"external-new" * 5, LAYOUT)
        store = CheckpointStore(location)
        assert store.publish(new_arc).ok
        assert store.read() == b"external-new" * 5
        leftovers = [n for n in os.listdir(td) if ".bak-" in n or ".stage-" in n]
        assert leftovers == []


def test_confirm_failure_triggers_rollback(monkeypatch=None):
    import stripefoundry.checkpoint as cp

    with tempfile.TemporaryDirectory() as td:
        location = os.path.join(td, "ckpt.arc")
        old_arc, _ = _archive(b"rollback-old" * 4, LAYOUT)
        publish_checkpoint(location, old_arc)
        new_arc, _ = _archive(b"rollback-new" * 4, LAYOUT)

        class BadReader(cp.CheckpointReader):
            def verify(self):
                raise ArchiveError("confirm_failed", "simulated new-reader failure")

        original = cp.CheckpointReader
        cp.CheckpointReader = BadReader
        try:
            try:
                publish_checkpoint(location, new_arc)
                raise AssertionError("publish should fail confirmation")
            except CheckpointPublishError as exc:
                assert exc.stage == "confirm"
                assert exc.rolled_back is True
        finally:
            cp.CheckpointReader = original
        assert open_checkpoint(location).read() == b"rollback-old" * 4
        leftovers = [n for n in os.listdir(td) if n.startswith(".ckpt.")]
        assert leftovers == []


def test_store_aliases_and_result_raise():
    with tempfile.TemporaryDirectory() as td:
        location = os.path.join(td, "ckpt.arc")
        arc, _ = _archive(b"alias" * 10, LAYOUT)
        store = CheckpointStore(location)
        assert store.receive(arc).ok
        assert store.replace(sf.archive_from_payload(b"alias2" * 10, LAYOUT)).committed
        result = store.try_publish(b"bad")
        assert not result.ok
        try:
            result.raise_if_failed()
            raise AssertionError("expected raise")
        except CheckpointPublishError:
            pass
        assert store.read() == b"alias2" * 10


# ---------------------------------------------------------------------------
# 规模与单条带工作内存
# ---------------------------------------------------------------------------

def test_large_scale_8192_stripes_streaming():
    layout = Layout(1, 1, 256)  # 恰好 8192 条带 * 2 槽 * 256 = 4 MiB 编码内容
    payload = bytes((i * 17 + 3) & 0xFF for i in range(8192 * 256))
    archive = sf.archive_from_payload(payload, layout)
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "large.arc")
        with open(path, "wb") as fh:
            fh.write(archive)

        tracemalloc.start()
        try:
            current, peak = tracemalloc.get_traced_memory()
            recovered = recover_archive(path)
            _current_after, peak_after = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert recovered == payload
        # 元数据清单 + 2 MiB 输出缓冲 + 单条带缓冲；实测峰值约 8 MiB，
        # 绝不应按全档槽负载/条带数堆叠工作内存
        assert peak_after < 32 * 1024 * 1024, peak_after
        report = verify_archive(path)
        assert report.stripes == 8192 and report.slot_records == 16384
        assert report.corrupt_slots == ()


def test_quota_is_finite_and_tight():
    layout = Layout(3, 2, 8)
    bundle = encode(PAYLOAD, layout)
    archive = build_archive(bundle.manifest, bundle.shards)
    report = verify_archive(archive)
    assert report.quota_bytes == len(archive)
    assert report.quota_bytes <= sf.MAX_ARCHIVE_BYTES


# ---------------------------------------------------------------------------

TESTS = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]


def main():
    failures = 0
    for test in TESTS:
        try:
            test()
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"FAIL {test.__name__}: {type(exc).__name__}: {exc}")
        else:
            print(f"PASS {test.__name__}")
    print(f"\n{len(TESTS) - failures}/{len(TESTS)} tests passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
