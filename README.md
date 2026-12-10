# Stripe Foundry

面向训练检查点存储工程师。输入为完全不透明的检查点字节、条带形状及可用分片。库返回可按清单逐段验证的恢复字节、修补分片与失效域裕度。

## 运行

使用 Python **3.11.2**，仅依赖标准库。在仓库根目录直接运行示例。

```sh
python3 -B -m stripefoundry encode
python3 -B -m stripefoundry --help
```

准备好基础镜像后可以离线构建和执行。`PYTHON_IMAGE` 可指向本地已有的等版本镜像标签。

```sh
docker build --pull=false --network=none -t stripe-foundry:local .
docker run --rm --network none stripe-foundry:local
```

## API 示例

```python
from stripefoundry import Layout, encode, recover, repair

payload = b"checkpoint weights"
bundle = encode(payload, Layout(data=3, parity=2, width=4))
available = [shard for shard in bundle.shards if shard.slot not in (0, 3)]
assert recover(bundle.manifest, available) == payload
print([(shard.number, shard.slot) for shard in repair(bundle.manifest, available)])
```

## 自包含归档与检查点替换（SFARC v1）

旧的“清单 JSON + 槽分片”可以顺序打包成**单个自包含二进制归档**
（公开头标识 `STRFARCH`、版本 1、固定 32 字节头与记录帧，结束于
零长度 END 记录），布局、`(条带号, 槽号)` 身份摘要与全档 SHA-256
全部沿用旧规则。格式的完整公开合同见
[ARCHIVE_FORMAT.md](ARCHIVE_FORMAT.md)。

```python
from stripefoundry import Layout, encode, open_checkpoint, publish_checkpoint
from stripefoundry.archive import build_archive, diagnose_archive, recover_archive

bundle = encode(b"checkpoint weights", Layout(3, 2, 8))
archive = build_archive(bundle.manifest, bundle.shards)   # 双向可读的归档字节
assert recover_archive(archive) == b"checkpoint weights"
print(diagnose_archive(archive)["code"])                  # verified

# 顺序接收并原子替换同一逻辑位置；失败时旧检查点仍可读
publish_checkpoint("/var/checkpoints/job-42/current.arc", archive)
with open_checkpoint("/var/checkpoints/job-42/current.arc") as reader:
    assert reader.read() == b"checkpoint weights"          # 单条带工作内存流式恢复
    assert recover(reader.manifest, reader.shards()) == b"checkpoint weights"  # 旧语义
```

`python3 -B -m stripefoundry archive` 会输出四类坏样本（错头、越界长度、
重复槽、记录截断）的分别原因，以及损坏槽恢复、读者快照与失败回滚的
可观察结果；`python3 -B tests/test_archive_checkpoint.py` 运行 28 项
回归测试（含 8192 条带规模与内存上限检查）。

[产品规格](PROJECT_SPEC.md)列出边界、模块职责和公开工作流。示例会核对可观察结果。正式测试套件留待后续工作。
