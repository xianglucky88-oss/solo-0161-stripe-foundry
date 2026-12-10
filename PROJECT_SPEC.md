# Stripe Foundry 产品规格

## 使用范围

- 使用者为训练检查点存储工程师。
- 输入为完全不透明的检查点字节、条带形状及可用分片。
- 输出为可按清单逐段验证的恢复字节、修补分片与失效域裕度。
- 模块间依次处理输入校验、系统码生成、字节条带、内容清单、损伤识别、解码与修补。

## 规则和边界

- 使用 GF(256) 和本原多项式 `0x11d`。生成矩阵前 k 行是单位阵，任意 k 个不同槽位均独立。每条带包含 k 个等宽数据槽和 m 个奇偶槽，末尾的填充不计入有效字节。
- 清单含原负载长度、全档 SHA-256 和逐槽 SHA-256。逐槽摘要绑定坐标。调用方从可信来源获得清单。摘要用于完整性校验。清单 JSON 版本为 1。
- `recover` 核对完整负载摘要。`read_range` 验证输入坐标集合，并对相交条带执行槽摘要与恢复核对。`repair` 返回缺失或已损坏槽的替换数据，由调用方负责写回。
- `scrub` 区分缺失和损坏。损坏槽按擦除处理。`assign` 轮转分配故障域，`domain_margins` 报告丢失某单域后还可容忍的额外擦除数，负数表示已无法保证恢复。
- 单归档上限为 8192 条带、10 万个槽及 4 MiB 已编码分片内容。k 和 m 均大于零且和至多 255，槽宽最多 65536 字节。
- 流式恢复两路独立：发布端预告布局与负载长度后发送 UTF-8 JSON 清单，存储端按 4 字节大端条带号、2 字节大端槽号与预告槽宽的槽内容供片。清单长度上限按解码后字符数计算，收尾即独立确认；区间待两路合法收尾并按旧规则核对后交付，清单非法、流截断、重复槽、可用槽不足与系统槽身份不符各自可区分。

## 当前工作流

| 命令参数 | 处理过程 | 可观察结果 | 边界 |
| --- | --- | --- | --- |
| `encode` | 将 73 字节分槽，生成校验分片，输出清单 | 产生 4 个条带共 20 槽且末端零填充 | 非法形状拒绝 |
| `decode` | 去掉每行两个分片，恢复系统槽，核对整份摘要 | 恢复 73 字节与输入一致 | 超过冗余量时报告失败条带 |
| `repair` | 剔除坏槽，构造修补槽，回填并复原 | 只修复第 1 与第 3 槽 | 不可解的损伤不返回部分修补 |
| `scrub` | 扫描混有错片和缺片的条带，输出状态 | 明确报告坏槽和缺槽 | 重复坐标被拒绝 |
| `manifest` | 编码清单，重新读入，恢复原负载 | 读入对象与原清单相同 | 未知版本被拒绝 |
| `range` | 选择跨边界半开区间，只恢复相交条带 | 得到 18 个匹配字节 | 相交层无解时失败 |
| `domains` | 轮转分配，逐域剥除，恢复检查 | 三个域裕度为 0、0、1 | 重复域名拒绝 |
| `rank` | 从生成矩阵取独立行，插入重复行再检查 | 秩从 3 下降到 2 | 重复并不虚增自由度 |
| `empty` | 编码空字节，用空槽集恢复 | 恢复空字节且无条带 | 非空请求越界 |
| `systematic` | 剥除全部奇偶槽，按原数据槽恢复 | 原样恢复且未读取奇偶槽 | 任一数据槽缺失时无解 |
| `restore` | 预告后流式读入清单，两路任意就绪与切分供片，收尾后交付区间 | 各就绪顺序与切分下确认与 18 个区间字节一致 | 五类失败各自单独出现时可区分 |

## 模块职责

| 路径 | 职责 |
| --- | --- |
| `stripefoundry/__init__.py` | 导出供训练检查点存储层消费的公开 API。 |
| `stripefoundry/__main__.py` | 从命令行运行受检的示例检查点工作流。 |
| `stripefoundry/announce.py` | 编码并校验发布端预告的布局与负载长度。 |
| `stripefoundry/assembly.py` | 流式校验清单形状并只保留相交条带的槽摘要。 |
| `stripefoundry/assessment.py` | 区分缺失、损坏和通过清单验证的输入槽。 |
| `stripefoundry/budget.py` | 限制单次存储操作的内存数据量和条带数。 |
| `stripefoundry/bundle.py` | 定义编码操作交付给存储宿主的清单和分片。 |
| `stripefoundry/byte_range.py` | 只恢复指定半开字节区间相交的条带。 |
| `stripefoundry/collection.py` | 按条带收集分片并拒绝重复或游离的槽位。 |
| `stripefoundry/combine.py` | 按有限域系数线性组合定宽字节槽。 |
| `stripefoundry/decoded.py` | 验证重建系统数据与清单的逐槽身份。 |
| `stripefoundry/demo.py` | 演示条带编码、擦除恢复、校验与故障域消费。 |
| `stripefoundry/digest.py` | 生成负载摘要及摘要字面校验。 |
| `stripefoundry/elimination.py` | 生成消元后的矩阵和实际主元列。 |
| `stripefoundry/encoding.py` | 创建按槽寻址的系统码分片及独立清单。 |
| `stripefoundry/field.py` | 实现有限域乘法、逆元和幂。 |
| `stripefoundry/generator.py` | 将 Vandermonde 行归一化成系统生成矩阵。 |
| `stripefoundry/integrity.py` | 将分片摘要与其条带和槽身份相绑定。 |
| `stripefoundry/inverse.py` | 用扩展矩阵解码系统的逆矩阵。 |
| `stripefoundry/join.py` | 按长短尾规则输出并验证完整负载。 |
| `stripefoundry/layout.py` | 约束每条带的数据槽数、奇偶槽数和字节宽度。 |
| `stripefoundry/manifest.py` | 验证清单大小、摘要形状与有效负载长度。 |
| `stripefoundry/margin.py` | 计算损失指定故障域后仍可承受的额外擦除数。 |
| `stripefoundry/placement.py` | 将有限槽均匀轮转分配给可辨识故障域。 |
| `stripefoundry/rank.py` | 核对任意候选所提供的独立方程数。 |
| `stripefoundry/reconstruction.py` | 将验证通过的槽还原为原始系统数据槽。 |
| `stripefoundry/recovery.py` | 按清单恢复一个条带或完整检查点。 |
| `stripefoundry/repair.py` | 按需重建损坏和缺失槽并核验待提交内容。 |
| `stripefoundry/scan.py` | 汇总整份归档的逐条带巡检结果。 |
| `stripefoundry/selection.py` | 挑选足够多可用槽并附带失效条带号。 |
| `stripefoundry/session.py` | 协调两路独立字节流完成区间恢复并区分失败类别。 |
| `stripefoundry/split.py` | 划分原负载并按照数据槽宽度填充短尾。 |
| `stripefoundry/stripe.py` | 为分片提供条带号与槽号两个坐标。 |
| `stripefoundry/supply.py` | 解析供片记录并只保留请求相交条带的分片。 |
| `stripefoundry/tables.py` | 构建 GF(256) 的原根幂表和对数表。 |
| `stripefoundry/tokens.py` | 将分块文本切成 JSON 词法单元并拒绝非法形状。 |
| `stripefoundry/wire.py` | 以确定版本和严格字段合同编码归档清单。 |

## 验证

使用 Python 3.11.2 执行公开示例，输出为 JSON。正式测试套件留待后续工作。
