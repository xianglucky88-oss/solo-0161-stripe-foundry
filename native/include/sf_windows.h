/*
 * sf_windows.h — 检查点宿主的原生条带编码入口。
 *
 * 宿主为各逻辑槽预留写入窗口，一次调用填好全部窗口并交付旧恢复入口
 * (stripefoundry.wire.loads / recover) 可读的完整清单。清单文本与旧
 * 编码路径 stripefoundry.encoding.encode + wire.dumps 逐字节一致。
 *
 * 该入口导出 C ABI：C 直接包含本头文件，C++ 经 extern "C" 包含，
 * Rust 经 extern "C" 块绑定（见 native/rust/sf_windows.rs）。
 *
 * 暂存约定：
 *  - 调用前已有的输入负载、预留输出窗口、实际交付的最终清单容量均
 *    不属于暂存，由调用方持有；
 *  - 原生侧为本次交付占用的全部工作缓冲（跨语言传递结构之外的堆上
 *    暂存、摘要暂存、复用缓冲）计入 sf_stats_t.native_staging_peak；
 *  - 宿主侧跨语言传递结构（窗口描述数组等）由宿主按同一口径补记；
 *  - staging_budget 为原生侧可用暂存上限，由宿主从整档中扣除宿主侧
 *    占用后传入；预算不足时调用在写入任何窗口前失败。
 *
 * 窗口约定：
 *  - 每个窗口描述一个逻辑槽：stripe 为条带号、slot 为槽号，ptr/len
 *    给出一段连续可写范围，len 必须等于槽宽；
 *  - 坐标集合必须齐全且唯一（恰好覆盖全部 条带数 × 槽数 个坐标）；
 *  - 窗口互不重叠，同一宿主缓冲中相邻（首尾相接）的窗口可以使用；
 *  - 任一窗口无效（包括最后一个）时，全部窗口保持原样，不做任何写入。
 */
#ifndef SF_WINDOWS_H
#define SF_WINDOWS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* 宿主可选的两档暂存上限（字节）。 */
#define SF_STAGING_LIMIT_8K 8192u
#define SF_STAGING_LIMIT_32K 32768u

/* 与旧归档限制一致的上限（stripefoundry.budget）。 */
#define SF_MAX_STRIPES 8192u
#define SF_MAX_SHARDS 100000u
#define SF_MAX_BYTES (4u * 1024u * 1024u)
#define SF_MAX_SLOTS_PER_STRIPE 255u
#define SF_MAX_WIDTH 65536u

enum {
    SF_OK = 0,                 /* 成功 */
    SF_ERR_ARGUMENT = 1,       /* 指针参数无效 */
    SF_ERR_LAYOUT = 2,         /* 槽数或槽宽越界 */
    SF_ERR_BUDGET = 3,         /* 负载超出旧归档限制 */
    SF_ERR_WINDOW_COUNT = 4,   /* 窗口数与坐标网格不符 */
    SF_ERR_WINDOW_INVALID = 5, /* 窗口坐标/宽度/重叠/可写性合同被破坏 */
    SF_ERR_STAGING = 6,        /* 暂存预算不足以制定分块计划 */
    SF_ERR_MANIFEST_CAPACITY = 7 /* 清单容量不足 */
};

typedef struct {
    uint8_t *ptr;   /* 窗口起始地址，必须可写 len 字节 */
    uint64_t len;   /* 必须等于槽宽 */
    uint32_t stripe;/* 条带号，0 <= stripe < 条带数 */
    uint32_t slot;  /* 槽号，0 <= slot < data + parity */
} sf_window_t;

typedef struct {
    uint64_t native_staging_peak; /* 本次调用原生侧暂存高水位（字节） */
} sf_stats_t;

/* 返回错误码的静态说明串。 */
const char *sf_strerror(int code);

/*
 * 计算该负载与布局下清单的确切字节数（与 wire.dumps 输出等长）。
 * 布局或负载非法时返回 0。
 */
uint64_t sf_manifest_size(uint32_t data, uint32_t parity, uint32_t width,
                          uint64_t payload_size);

/*
 * 一次调用填好全部窗口并写出完整清单。
 *
 * payload/payload_size：调用前已存在的输入（不计暂存）；payload_size
 *   为 0 时 payload 可为 NULL。
 * data/parity/width：条带形状，与 stripefoundry.layout.Layout 同约束。
 * windows/window_count：预留输出窗口（不计暂存），坐标齐全且唯一，
 *   数组本身在调用期间保持原样。
 * staging_budget：原生侧暂存上限（字节）。
 * manifest/manifest_cap：宿主预留的最终清单容量（不计暂存），容量
 *   须不小于 sf_manifest_size 的结果；写出内容不含 NUL 结尾。
 * manifest_len：实际写出的清单字节数，等于 sf_manifest_size 的结果。
 * stats：可空；非空时回填原生侧暂存高水位。
 *
 * 返回 SF_OK 表示成功；任何非零返回都表示未写入任何窗口。
 */
int sf_encode_windows(const uint8_t *payload, uint64_t payload_size,
                      uint32_t data, uint32_t parity, uint32_t width,
                      const sf_window_t *windows, uint64_t window_count,
                      uint64_t staging_budget,
                      char *manifest, uint64_t manifest_cap,
                      uint64_t *manifest_len,
                      sf_stats_t *stats);

#ifdef __cplusplus
}
#endif

#endif /* SF_WINDOWS_H */
