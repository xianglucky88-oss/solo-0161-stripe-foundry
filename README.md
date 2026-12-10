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

流式区间恢复时两路独立供给：发布端先预告再发清单，存储端任意顺序供片。

```python
from stripefoundry import Session
from stripefoundry.announce import encode as announce
from stripefoundry.supply import encode as record
from stripefoundry import dumps

session = Session(5, 14)
session.feed_publish(announce(bundle.manifest.layout, bundle.manifest.size)
                     + dumps(bundle.manifest).encode("utf-8"))
confirmation = session.finish_publish()      # 清单收尾即独立确认
session.feed_supply(b"".join(record(s) for s in available if s.number in (0, 1)))
session.finish_supply()
data = session.result()                      # 两路收尾后交付区间字节
```

[产品规格](PROJECT_SPEC.md)列出边界、模块职责和公开工作流。示例会核对可观察结果。正式测试套件留待后续工作。
