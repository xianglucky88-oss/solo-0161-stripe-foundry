# SFARC v1：Stripe Foundry 自包含检查点归档格式

本文件是归档格式的公开合同，与 `stripefoundry/archive.py` 中的实现一一对应。
发送端与接收端使用同一套读写代码（`build_archive` / `parse_archive`、
`ArchiveWriter` / `ArchiveDecoder`）即可互相读写；任何第三方实现按本文件
也应能解析归档。

设计目标：把原先“一份 JSON 清单 + 一组按坐标寻址的槽分片”顺序打包成
**单个自包含二进制文件**，支持顺序接收、有限额度内解析、逐槽身份核对、
单条带规模工作内存恢复，以及检查点位置上的原子替换。

旧规则完全不变：

- GF(256)、本原多项式 `0x11d`、系统码生成矩阵前 k 行为单位阵、任意 k 个
  不同槽独立（见 `stripefoundry/field.py`、`generator.py`）。
- 布局 `Layout(data=k, parity=m, width=w)`：k、m ≥ 1，k+m ≤ 255，w ≤ 65536；
  单归档 S ≤ 8192 条带、H = S·(k+m) ≤ 100000 槽、已编码槽内容
  S·(k+m)·w ≤ 4 MiB（`stripefoundry/budget.py`）。
- 清单 JSON 版本仍为 1，字段恰好是
  `version, layout, size, payload_hash, hashes`（`stripefoundry/wire.py`）。
- 槽身份摘要仍为
  `SHA-256(stripe_number.to_bytes(4,'big') + slot_number.to_bytes(2,'big') + data)`
  （`stripefoundry/integrity.py`），与 `hashes[stripe][slot]` 绑定。
- 全档摘要仍为 `SHA-256(原负载前 size 个有效字节)`；最后一条带的短尾
  零填充只参与槽定宽记录，**不**计入全档摘要。

## 1. 字节布局总览

```
+----------------+--------------------------------------------------+
| Header (32 B)  | 固定头，见 §2                                    |
+----------------+--------------------------------------------------+
| ManifestRecord | 一条 type=1 的记录，负载为旧清单 JSON（UTF-8）    |
+----------------+--------------------------------------------------+
| SlotRecord × H | H = S·(k+m) 条 type=2 记录，规范顺序，见 §4       |
+----------------+--------------------------------------------------+
| EndRecord      | 一条 type=0xEE、length=0 的结束记录，见 §5         |
+----------------+--------------------------------------------------+
```

所有整数均为大端（network byte order）。多字节字段不使用对齐填充。

## 2. 公开头标识、版本与长度范围（固定 32 字节）

| 偏移 | 长度 | 字段 | 取值范围 / 语义 |
|---:|---:|---|---|
| 0 | 8 | `magic` | 公开头标识，ASCII `STRFARCH`（`MAGIC`）。错头首先比对该字段。 |
| 8 | 1 | `version` | 归档格式版本，当前为 `1`（`ARCHIVE_VERSION`）；非 1 拒绝。 |
| 9 | 1 | `header_size` | 固定 `32`。 |
| 10 | 2 | `flags` | 保留位，v1 必须为 `0`。 |
| 12 | 1 | `data` | k，数据槽数，正整数；与 parity 之和 ≤ 255。 |
| 13 | 1 | `parity` | m，奇偶槽数，正整数。 |
| 14 | 4 | `width` | 槽宽 w，1..65536（u32，因此 65536 可直接表示）。 |
| 18 | 4 | `stripe_count` | S = `ceil(N / (k·w))`，0..8192。 |
| 22 | 4 | `slot_count` | H = S·(k+m)，0..100000。 |
| 26 | 4 | `payload_size` | N，原负载有效长度，0..4 MiB。 |
| 30 | 2 | `reserved` | 保留，必须为 `0`。 |

头部自洽性必须同时满足旧预算合同：`budget.check(N, Layout(k,m,w))`
返回的条带数等于 `stripe_count`，且 `slot_count == S·(k+m)`。任何
违反都按“越界长度/布局预算”拒绝（错误码 `length_out_of_range`）。

## 3. 记录帧

每条记录由 6 字节帧头和负载组成：

| 偏移 | 长度 | 字段 | 说明 |
|---:|---:|---|---|
| 0 | 1 | `record_type` | `1`=MANIFEST，`2`=SLOT，`0xEE`=END。 |
| 1 | 1 | `flags` | 保留，必须为 `0`。 |
| 2 | 4 | `length` | 负载字节数（u32）。接收端不相信该值可直接分配，而是按类型范围与归档额度校验。 |

### 3.1 清单记录（MANIFEST，type=1）

- 恰好一条，且必须是头之后的第一条记录。
- 负载是 `wire.dumps(Manifest)` 的紧凑、排序键 JSON 的 UTF-8 字节；
  解析仍走 `wire.loads` 的严格字段合同（未知版本、多余/缺失字段、
  摘要形状错误、哈希行数与布局不符均拒绝，错误码 `bad_manifest`）。
- 负载长度范围 `1..16 MiB`（`MAX_MANIFEST_BYTES`，沿用旧清单上限）；
  越界报 `manifest_length_out_of_range` / `length_out_of_range`。
- 头部的 `layout/payload_size/stripe_count` 必须与清单一致，否则
  `header_manifest_mismatch`。

清单记录承载全部逐槽摘要，是槽身份与全档摘要的可信合同。

### 3.2 槽记录（SLOT，type=2）

负载布局固定为 12 字节身份头 + 定宽数据：

| 偏移（负载内） | 长度 | 字段 | 说明 |
|---:|---:|---|---|
| 0 | 4 | `stripe_number` | u32 BE，必须 `0 ≤ n < S`。 |
| 4 | 2 | `slot_number` | u16 BE，必须 `0 ≤ s < k+m`。 |
| 6 | `width` | `slot_data` | 恰好 w 字节；系统数据槽含短尾零填充，奇偶槽为 GF 编码块。 |

因此 SLOT 帧的 `length` 必须**恰为** `6 + width`；不符即
`length_out_of_range`。

记录顺序为规范顺序：第 `j` 条槽记录（从 0 计）的坐标必须是
`(j // (k+m), j % (k+m))`，即条带升序、条带内槽号升序。坐标用
`bytearray(H)` 台账去重：同一 `(n,s)` 第二次出现即
`duplicate_slot`（无论插在中间还是追加在 END 之前）。坐标越界报
`slot_coordinate_out_of_range`，乱序报 `slot_record_out_of_order`。

槽数据的身份核对沿用旧 `shard_digest`：

```
digest = sha256( stripe_number(4,big) + slot_number(2,big) + slot_data )
assert digest == manifest.hashes[stripe_number][slot_number]
```

归档是完整自包含文件：H 条槽记录必须齐全。槽字节损坏（摘要不符）
属于“结构合法但槽损坏”，按旧评估/恢复流程作为擦除处理，而不是格式
错误；缺少整条记录则属于截断/不完整。

### 3.3 结束记录（END，type=0xEE）

- 恰好一条，`flags=0`、`length=0`。
- 结束条件（完整归档关闭）同时满足：
  1. 已读到一条合法 MANIFEST；
  2. 已读到恰好 H 条坐标合法、唯一且顺序正确的 SLOT；
  3. 下一条帧是合法 END；
  4. END 之后读取到 EOF，没有任何尾随字节。
- 在应读记录时遇到 EOF（包括 END 缺失、某条负载短读、头不足 32 字节）
  一律报 `truncated_record` / `truncated_header`；END 提前出现报截断；
  END 后有字节报 `trailing_bytes_after_end`。

## 4. 有限字节额度

读完 MANIFEST 帧长度 `M` 后，接收端按头部合法布局计算本归档的精确额度：

```
quota = 32
      + (6 + M)                         # 固定头 + MANIFEST 帧与负载
      + H * (6 + 6 + width)            # 每条 SLOT：帧头 6 + 身份 6 + 定宽数据
      + 6                               # END 帧
```

所有帧长度与读取量都不得使累计消费超过 `quota`；全局硬上限
`MAX_ARCHIVE_BYTES = 22,171,564`（按 S/H/w/N 的旧预算极限推导，约
21.1 MiB）。长度字段是 u32 并不意味着可以分配 4 GiB：类型专属范围、
`quota` 与硬上限在读取前校验。检查点落盘的临时接收文件也按同一硬上限
计数，超限即 `length_out_of_range` 并清理。

## 5. 接收校验与恢复语义

`verify_archive(source)` / `recover_archive(source)` 的流式流程：

1. 读并校验固定头（魔数、版本、不变量、布局与预算、计数自洽）。
2. 读并解析 MANIFEST，交叉核对头部，计算 `quota`。
3. 按规范顺序逐条读取 SLOT，用一个 H 字节坐标台账查重复；每条带收齐
   `k+m` 个槽后立即：
   - `assess`：逐槽重算身份摘要，分出 good / corrupt（长度不符或摘要不符）；
   - `recover_stripe`：`choose` 取前 k 个已验证槽；不足 k 抛
     `Unrecoverable`（`recovery_failed`）；否则 GF(256) 重建 k 个系统
     数据块，`decoded.verify` 逐槽核对重建身份；
   - 把本条带系统块拼接后只取原负载落在该条带的有效长度
     `min(N - n·k·w, k·w)`（末条带剔除短尾零填充）喂入 SHA-256，
     必要时写入预分配的 N 字节输出缓冲对应切片。
4. 读 END 并确认 EOF（归档关闭）。
5. 比对计算摘要与 `manifest.payload_hash`；不符抛
   `payload_digest_mismatch`。

数据通路任意时刻只持有当前条带的槽字典（≤ k+m 个 w 字节块）与重建块，
外加 N 字节输出缓冲和清单元数据；工作内存不随总条带数增长。

当某槽损坏但每条带仍有 ≥ k 个摘要通过的槽时，归档照常验证通过并恢复
完整负载，报告中给出 `corrupt_slots`；这与旧 `recover` 规则一致。

## 6. 检查点位置与原子替换

`stripefoundry.checkpoint` 以逻辑路径 `location`（当前确认归档的文件
路径）为检查点位置：

- `open_checkpoint(location)` 返回 `CheckpointReader`：打开时即读取头与
  清单并持有文件句柄，固定到当时的 inode；后续 `read()` /
  `read_range()` / `shards()` / `verify()` 都在该句柄上重扫该版本。
  路径被替换后，已打开读者仍读完打开时的完整版本。
- `publish_checkpoint(location, source)`（别名
  `receive_checkpoint` / `replace_checkpoint` / `install_checkpoint`）：
  1. 顺序接收 bytes/路径/二进制流到同目录隐藏临时文件，受额度限制；
  2. 对临时文件做完整流式校验与恢复；失败即清理临时文件并抛
     `CheckpointPublishError`，`location` 不动；
  3. 校验通过后保留旧档（优先 `os.link` 硬链接备份，不复制数据块；
     不支持时 `os.rename` 到备份名）；
  4. `os.replace(staging, location)` 原子切换并 fsync 目录；
  5. **用全新 `CheckpointReader(location)` 再跑一次完整验证**；这一步
     成功才返回 `PublishResult(ok=True, committed=True)`；失败则把旧档
     原子换回 `location`（回滚）并报告。
- 任何时刻按 `location` 新打开的读者只会看到一份完整旧档或完整新档；
  错头、长度/布局预算错误、接收写入晚到失败、替换或新读者确认失败都
  不会暴露半份新档，且失败后同一逻辑位置仍可读到上一次确认的完整
  检查点。
- 替换瞬间目录内物理上最多并存完整旧档与完整新档各一份（硬链接备份
  共享旧 inode 数据块，改名备份不复制），2 份归档的存储预算足够。

## 7. 错误码与原因报告

`ArchiveError.code` 为稳定机器可读码；`diagnose_archive(source)`
返回 JSON 安全字典 `{ok, code, reason, message, detail}`，CLI
`python3 -B -m stripefoundry archive` 会对四类良性变异样本分别打印：

| 样本变异 | 错误码 | 中文原因 |
|---|---|---|
| 覆盖前 8 字节魔数 | `bad_magic` | 错头：公开头标识不是 `STRFARCH` |
| 版本字节改 2 | `unsupported_version` | 错头：归档版本不受支持 |
| 槽帧 length 改超大/不符 | `length_out_of_range` | 越界长度：超出类型范围或有限额度 |
| 头部计数突破旧预算 | `length_out_of_range` | 越界长度：布局/条带/槽/内容预算 |
| 插入/追加重复槽记录 | `duplicate_slot` | 重复槽：同一 (条带, 槽) 坐标多次出现 |
| 任意位置截断 | `truncated_record` / `truncated_header` | 记录截断：记录未读完即 EOF |
| 结构合法但有效槽不足 | `recovery_failed` | 有效槽不足，无法按旧规则恢复 |
| 恢复后摘要不符 | `payload_digest_mismatch` | 全档负载摘要不一致 |

## 8. 最小用法

```python
from stripefoundry import Layout, encode, open_checkpoint, publish_checkpoint
from stripefoundry.archive import build_archive, recover_archive, diagnose_archive

payload = b"checkpoint weights"
layout = Layout(data=3, parity=2, width=4)
bundle = encode(payload, layout)

# 发送端：清单 + 全部槽 -> 单个自包含归档
archive_bytes = build_archive(bundle.manifest, bundle.shards)
with open("/incoming/checkpoint.arc", "wb") as fh:
    fh.write(archive_bytes)

# 接收端：先诊断/恢复，再在检查点位置原子替换
report = diagnose_archive("/incoming/checkpoint.arc")
assert report["ok"]
publish_checkpoint("/var/checkpoints/job-42/current.arc", "/incoming/checkpoint.arc")

# 读取端：按位置打开，旧清单与槽语义仍然可用
reader = open_checkpoint("/var/checkpoints/job-42/current.arc")
assert reader.read() == payload
from stripefoundry import recover
assert recover(reader.manifest, reader.shards()) == payload
```

直接观察全部契约（四类坏样本原因、损坏槽恢复、替换与回滚）：

```sh
python3 -B -m stripefoundry archive
python3 -B tests/test_archive_checkpoint.py
```
