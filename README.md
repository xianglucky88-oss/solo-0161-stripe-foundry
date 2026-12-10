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

[产品规格](PROJECT_SPEC.md)列出边界、模块职责和公开工作流。示例会核对可观察结果。正式测试套件留待后续工作。

## 原生窗口交付

检查点宿主可为各逻辑槽预留写入窗口，经 `native/` 下的原生入口（C ABI，
C/C++/Rust 均可接入）一次调用填好全部窗口并拿到旧恢复入口可读的完整清单。
宿主可按 8 KiB 或 32 KiB 暂存档位交付，默认档位由 `reports/tier_defaults.json`
按布局给出。详见 [native/README.md](native/README.md)。

```sh
make -C native            # 构建原生库
make -C native test       # C 检查与 C++ 冒烟
python3 tests/test_windowed.py   # 新旧路径一致性
python3 tools/bench.py           # 生成性能报告与默认档位
```
