/*
 * sf_windows.c — 检查点宿主的原生条带编码入口。
 *
 * 与旧 Python 路径逐字节一致：
 *  - GF(256)，本原多项式 0x11d，生成矩阵前 k 行为单位阵
 *    （stripefoundry.tables / field / generator）；
 *  - 短尾按数据槽宽零填充（stripefoundry.split）；
 *  - 槽摘要 = SHA-256(条带号 4 字节大端 || 槽号 2 字节大端 || 槽字节)
 *    （stripefoundry.integrity），负载摘要 = SHA-256(负载)；
 *  - 清单 JSON 与 stripefoundry.wire.dumps 逐字节一致。
 *
 * 暂存口径：本文件内每一次堆上工作缓冲都计入 ledger，峰值经
 * sf_stats_t.native_staging_peak 上报。GF 幂/对数表为程序级常量，
 * 跨调用共享，不属于为单次交付占用的工作缓冲。
 */
#include "sf_windows.h"
#include "sha256.h"

#include <stdlib.h>
#include <string.h>

/* ---------------------------------------------------------------- 暂存台账 */

typedef struct {
    uint64_t current;
    uint64_t peak;
} sf_ledger;

static void led_add(sf_ledger *led, uint64_t size)
{
    led->current += size;
    if (led->current > led->peak)
        led->peak = led->current;
}

static void led_sub(sf_ledger *led, uint64_t size)
{
    led->current -= size;
}

/* ------------------------------------------------------------- GF(256) 表 */

static uint8_t GF_EXP[510];
static uint8_t GF_LOG[256];
static int GF_READY = 0;

static void gf_init(void)
{
    uint32_t value = 1;
    int exponent;
    if (GF_READY)
        return;
    for (exponent = 0; exponent < 255; exponent++) {
        GF_EXP[exponent] = GF_EXP[exponent + 255] = (uint8_t)value;
        GF_LOG[value] = (uint8_t)exponent;
        value <<= 1;
        if (value & 256u)
            value ^= 0x11du;
    }
    GF_READY = 1;
}

static uint8_t gf_mul(uint8_t left, uint8_t right)
{
    if (left && right)
        return GF_EXP[GF_LOG[left] + GF_LOG[right]];
    return 0;
}

static uint8_t gf_pow(uint8_t value, uint32_t exponent)
{
    if (exponent == 0)
        return 1;
    if (!value)
        return 0;
    return GF_EXP[(GF_LOG[value] * exponent) % 255u];
}

static uint8_t gf_reciprocal(uint8_t value)
{
    return GF_EXP[255 - GF_LOG[value]];
}

/* ------------------------------------------------------- 系统生成矩阵系数 */

/*
 * 计算全部奇偶行的系数：coefs[p * data + k] 为第 p 个奇偶槽对第 k 个
 * 数据槽的系数，与 stripefoundry.generator.systematic 的行一致。
 * scratch 布局：aug(data × 2data) | row(data)。返回 0 成功。
 */
static int parity_coefficients(uint32_t data, uint32_t slots, uint8_t *coefs,
                               uint8_t *scratch)
{
    uint8_t *aug = scratch;            /* data 行，每行 2*data 列 */
    uint8_t *row = scratch + (uint64_t)data * 2u * data;
    uint32_t i, j, x, pivots = 0;

    for (i = 0; i < data; i++) {
        for (j = 0; j < data; j++)
            aug[i * 2u * data + j] = gf_pow((uint8_t)i, j);
        for (j = 0; j < data; j++)
            aug[i * 2u * data + data + j] = (uint8_t)(i == j);
    }

    for (j = 0; j < data && pivots < data; j++) {
        uint32_t pivot = pivots;
        uint8_t scale;
        while (pivot < data && !aug[pivot * 2u * data + j])
            pivot++;
        if (pivot == data)
            continue;
        if (pivot != pivots) {
            for (i = 0; i < 2u * data; i++) {
                uint8_t t = aug[pivots * 2u * data + i];
                aug[pivots * 2u * data + i] = aug[pivot * 2u * data + i];
                aug[pivot * 2u * data + i] = t;
            }
        }
        scale = gf_reciprocal(aug[pivots * 2u * data + j]);
        for (i = 0; i < 2u * data; i++)
            aug[pivots * 2u * data + i] = gf_mul(scale, aug[pivots * 2u * data + i]);
        for (x = 0; x < data; x++) {
            uint8_t factor;
            if (x == pivots)
                continue;
            factor = aug[x * 2u * data + j];
            if (!factor)
                continue;
            for (i = 0; i < 2u * data; i++)
                aug[x * 2u * data + i] ^= gf_mul(factor, aug[pivots * 2u * data + i]);
        }
        pivots++;
    }
    if (pivots != data)
        return -1;

    /* G[x][k] = sum_i x^i * inv[i][k]，取 x = data .. slots-1 的奇偶行。 */
    for (x = data; x < slots; x++) {
        for (i = 0; i < data; i++)
            row[i] = gf_pow((uint8_t)x, i);
        for (j = 0; j < data; j++) {
            uint8_t acc = 0;
            for (i = 0; i < data; i++)
                acc ^= gf_mul(row[i], aug[i * 2u * data + data + j]);
            coefs[(x - data) * data + j] = acc;
        }
    }
    return 0;
}

/* ------------------------------------------------------------- 清单写出 */

typedef struct {
    char *buf;
    uint64_t cap;
    uint64_t pos;
} sf_cursor;

static void cur_char(sf_cursor *cur, char c)
{
    if (cur->pos < cur->cap)
        cur->buf[cur->pos] = c;
    cur->pos++;
}

static void cur_str(sf_cursor *cur, const char *s)
{
    while (*s)
        cur_char(cur, *s++);
}

static void cur_uint(sf_cursor *cur, uint64_t value)
{
    char tmp[20];
    int n = 0;
    do {
        tmp[n++] = (char)('0' + value % 10u);
        value /= 10u;
    } while (value);
    while (n)
        cur_char(cur, tmp[--n]);
}

static void cur_hex(sf_cursor *cur, const uint8_t *digest)
{
    static const char HEX[] = "0123456789abcdef";
    int i;
    for (i = 0; i < 32; i++) {
        cur_char(cur, HEX[digest[i] >> 4]);
        cur_char(cur, HEX[digest[i] & 15]);
    }
}

static uint64_t digits10(uint64_t value)
{
    uint64_t n = 1;
    while (value >= 10u) {
        value /= 10u;
        n++;
    }
    return n;
}

/* 与 wire.dumps 输出等长；调用前布局与负载必须已通过校验。 */
static uint64_t manifest_len_exact(uint64_t stripes, uint32_t slots,
                                   uint32_t data, uint32_t parity,
                                   uint32_t width, uint64_t size)
{
    uint64_t hashes = stripes ? 2 + stripes * (67u * slots + 1u) + (stripes - 1u) : 2u;
    return 127u + hashes + digits10(data) + digits10(parity) + digits10(width) +
           digits10(size);
}

/* ------------------------------------------------------------- 布局校验 */

static int layout_valid(uint32_t data, uint32_t parity, uint32_t width)
{
    if (!data || !parity || !width)
        return 0;
    if (data + parity > SF_MAX_SLOTS_PER_STRIPE || width > SF_MAX_WIDTH)
        return 0;
    return 1;
}

/* 与 stripefoundry.budget.check 一致；返回条带数，非法时返回 0 并置 *err。 */
static uint64_t budget_stripes(uint64_t size, uint32_t data, uint32_t parity,
                               uint32_t width, int *err)
{
    uint64_t span = (uint64_t)data * width;
    uint64_t slots = (uint64_t)data + parity;
    uint64_t stripes = size / span + (size % span ? 1u : 0u);
    *err = 0;
    if (stripes > SF_MAX_STRIPES || stripes * slots > SF_MAX_SHARDS ||
        stripes * slots * width > SF_MAX_BYTES)
        *err = 1;
    return stripes;
}

uint64_t sf_manifest_size(uint32_t data, uint32_t parity, uint32_t width,
                          uint64_t payload_size)
{
    int err;
    uint64_t stripes;
    if (!layout_valid(data, parity, width))
        return 0;
    stripes = budget_stripes(payload_size, data, parity, width, &err);
    if (err)
        return 0;
    return manifest_len_exact(stripes, data + parity, data, parity, width,
                              payload_size);
}

const char *sf_strerror(int code)
{
    switch (code) {
    case SF_OK: return "ok";
    case SF_ERR_ARGUMENT: return "invalid argument";
    case SF_ERR_LAYOUT: return "layout exceeds field or shard limits";
    case SF_ERR_BUDGET: return "archive exceeds stripe or byte budget";
    case SF_ERR_WINDOW_COUNT: return "window count does not match coordinate grid";
    case SF_ERR_WINDOW_INVALID: return "window set violates coordinate or range contract";
    case SF_ERR_STAGING: return "staging budget too small for delivery plan";
    case SF_ERR_MANIFEST_CAPACITY: return "manifest capacity too small";
    default: return "unknown error";
    }
}

/* ------------------------------------------------------------- 编码入口 */

int sf_encode_windows(const uint8_t *payload, uint64_t payload_size,
                      uint32_t data, uint32_t parity, uint32_t width,
                      const sf_window_t *windows, uint64_t window_count,
                      uint64_t staging_budget,
                      char *manifest, uint64_t manifest_cap,
                      uint64_t *manifest_len,
                      sf_stats_t *stats)
{
    sf_ledger led = {0, 0};
    uint32_t slots, slot;
    uint64_t span, stripes, total, needed, bitmap_bytes, fixed, chunk;
    uint64_t i, j;
    int err = 0, rc = SF_OK;
    uint8_t *bitmap = NULL, *coefs = NULL, *tables = NULL, *mat = NULL,
            *chunk_buf = NULL;
    sf_sha256 *sha = NULL;
    uint8_t payload_digest[32];
    sf_cursor cur;
    uint64_t mat_bytes;

    /* ---- 参数与布局（任何写入之前完成全部校验） ---- */
    if (!manifest_len)
        return SF_ERR_ARGUMENT;
    *manifest_len = 0;
    if (payload_size && !payload)
        return SF_ERR_ARGUMENT;
    if (!layout_valid(data, parity, width))
        return SF_ERR_LAYOUT;
    slots = data + parity;
    span = (uint64_t)data * width;
    stripes = budget_stripes(payload_size, data, parity, width, &err);
    if (err)
        return SF_ERR_BUDGET;
    total = stripes * slots;
    if (window_count != total)
        return SF_ERR_WINDOW_COUNT;
    if (total && !windows)
        return SF_ERR_ARGUMENT;
    needed = manifest_len_exact(stripes, slots, data, parity, width, payload_size);
    if (!manifest || manifest_cap < needed)
        return SF_ERR_MANIFEST_CAPACITY;

    gf_init();

    /* ---- 暂存计划：分块大小由预算决定，两档交付同样结果 ---- */
    bitmap_bytes = (total + 7u) / 8u;
    mat_bytes = (uint64_t)data * 2u * data + data;
    fixed = bitmap_bytes + (uint64_t)parity * data + (uint64_t)data * 256u +
            sizeof(sf_sha256) + mat_bytes;
    if (staging_budget < fixed + 1024u)
        return SF_ERR_STAGING;
    chunk = staging_budget - fixed;
    if (chunk > width)
        chunk = width;
    chunk &= ~(uint64_t)63u;
    if (chunk < 1024u)
        return SF_ERR_STAGING;

    /* ---- 占用暂存（全部计入台账） ---- */
    bitmap = (uint8_t *)calloc(1, bitmap_bytes ? bitmap_bytes : 1u);
    led_add(&led, bitmap_bytes);
    coefs = (uint8_t *)malloc((uint64_t)parity * data);
    led_add(&led, (uint64_t)parity * data);
    tables = (uint8_t *)malloc((uint64_t)data * 256u);
    led_add(&led, (uint64_t)data * 256u);
    sha = (sf_sha256 *)malloc(sizeof(sf_sha256));
    led_add(&led, sizeof(sf_sha256));
    mat = (uint8_t *)malloc(mat_bytes);
    led_add(&led, mat_bytes);
    chunk_buf = (uint8_t *)malloc(chunk);
    led_add(&led, chunk);
    if (!bitmap || !coefs || !tables || !sha || !mat || !chunk_buf) {
        rc = SF_ERR_STAGING;
        goto done;
    }

    /* ---- 窗口校验：坐标齐全唯一、等宽、互不重叠（相邻可用） ---- */
    for (i = 0; i < total; i++) {
        const sf_window_t *w = &windows[i];
        uint64_t coord;
        if (!w->ptr || w->len != width || w->stripe >= stripes || w->slot >= slots) {
            rc = SF_ERR_WINDOW_INVALID;
            goto done;
        }
        coord = (uint64_t)w->stripe * slots + w->slot;
        if (bitmap[coord / 8u] & (uint8_t)(1u << (coord % 8u))) {
            rc = SF_ERR_WINDOW_INVALID;
            goto done;
        }
        bitmap[coord / 8u] |= (uint8_t)(1u << (coord % 8u));
    }
    for (i = 0; i < total; i++) {
        uintptr_t a0 = (uintptr_t)windows[i].ptr;
        uintptr_t a1 = a0 + windows[i].len;
        for (j = i + 1; j < total; j++) {
            uintptr_t b0 = (uintptr_t)windows[j].ptr;
            uintptr_t b1 = b0 + windows[j].len;
            if (a0 < b1 && b0 < a1) {
                rc = SF_ERR_WINDOW_INVALID;
                goto done;
            }
        }
    }

    /* ---- 奇偶系数 ---- */
    if (parity_coefficients(data, slots, coefs, mat) != 0) {
        rc = SF_ERR_LAYOUT;
        goto done;
    }

    /* ---- 负载摘要（直接从输入读取，不产生副本） ---- */
    sf_sha256_init(sha);
    sf_sha256_update(sha, payload, (size_t)payload_size);
    sf_sha256_final(sha, payload_digest);

    /* ---- 按坐标序填充窗口并同步写出清单 ---- */
    cur.buf = manifest;
    cur.cap = manifest_cap;
    cur.pos = 0;
    cur_str(&cur, "{\"hashes\":[");

    {
        uint64_t stripe_no;
        for (stripe_no = 0; stripe_no < stripes; stripe_no++) {
            if (stripe_no)
                cur_char(&cur, ',');
            cur_char(&cur, '[');
            for (slot = 0; slot < slots; slot++) {
                const sf_window_t *w = NULL;
                uint8_t key[6];
                uint8_t digest[32];
                if (slot)
                    cur_char(&cur, ',');
                for (i = 0; i < total; i++) {
                    if (windows[i].stripe == stripe_no && windows[i].slot == slot) {
                        w = &windows[i];
                        break;
                    }
                }
                if (!w) { /* 校验已保证坐标齐全，此处仅为防御 */
                    rc = SF_ERR_WINDOW_INVALID;
                    goto done;
                }
                key[0] = (uint8_t)(stripe_no >> 24);
                key[1] = (uint8_t)(stripe_no >> 16);
                key[2] = (uint8_t)(stripe_no >> 8);
                key[3] = (uint8_t)stripe_no;
                key[4] = (uint8_t)(slot >> 8);
                key[5] = (uint8_t)slot;
                sf_sha256_init(sha);
                sf_sha256_update(sha, key, sizeof(key));
                if (slot < data) {
                    /* 数据槽：负载切片，短尾零填充 */
                    uint64_t src = stripe_no * span + (uint64_t)slot * width;
                    uint64_t avail = 0;
                    if (src < payload_size) {
                        avail = payload_size - src;
                        if (avail > width)
                            avail = width;
                    }
                    if (avail)
                        memcpy(w->ptr, payload + src, (size_t)avail);
                    memset(w->ptr + avail, 0, (size_t)(width - avail));
                    sf_sha256_update(sha, w->ptr, width);
                } else {
                    /* 奇偶槽：在暂存分块中累积，刷入窗口，摘要取自暂存 */
                    uint32_t p = slot - data;
                    uint64_t off;
                    for (i = 0; i < data; i++) {
                        uint8_t coef = coefs[(uint64_t)p * data + i];
                        uint8_t *t = tables + i * 256u;
                        uint64_t b;
                        for (b = 0; b < 256u; b++)
                            t[b] = gf_mul(coef, (uint8_t)b);
                    }
                    for (off = 0; off < width; off += chunk) {
                        uint64_t c = width - off;
                        uint32_t k;
                        if (c > chunk)
                            c = chunk;
                        memset(chunk_buf, 0, (size_t)c);
                        for (k = 0; k < data; k++) {
                            uint64_t src = stripe_no * span + (uint64_t)k * width + off;
                            uint64_t avail;
                            const uint8_t *t, *srcp;
                            uint64_t b;
                            if (!coefs[(uint64_t)p * data + k] || src >= payload_size)
                                continue;
                            avail = payload_size - src;
                            if (avail > c)
                                avail = c;
                            t = tables + (uint64_t)k * 256u;
                            srcp = payload + src;
                            for (b = 0; b < avail; b++)
                                chunk_buf[b] ^= t[srcp[b]];
                        }
                        sf_sha256_update(sha, chunk_buf, (size_t)c);
                        memcpy(w->ptr + off, chunk_buf, (size_t)c);
                    }
                }
                sf_sha256_final(sha, digest);
                cur_char(&cur, '"');
                cur_hex(&cur, digest);
                cur_char(&cur, '"');
            }
            cur_char(&cur, ']');
        }
    }

    cur_str(&cur, "],\"layout\":[");
    cur_uint(&cur, data);
    cur_char(&cur, ',');
    cur_uint(&cur, parity);
    cur_char(&cur, ',');
    cur_uint(&cur, width);
    cur_str(&cur, "],\"payload_hash\":\"");
    cur_hex(&cur, payload_digest);
    cur_str(&cur, "\",\"size\":");
    cur_uint(&cur, payload_size);
    cur_str(&cur, ",\"version\":1}");

    *manifest_len = cur.pos;
    if (stats)
        stats->native_staging_peak = led.peak;

done:
    if (chunk_buf) { led_sub(&led, chunk); free(chunk_buf); }
    if (mat) { led_sub(&led, mat_bytes); free(mat); }
    if (sha) { led_sub(&led, sizeof(sf_sha256)); free(sha); }
    if (tables) { led_sub(&led, (uint64_t)data * 256u); free(tables); }
    if (coefs) { led_sub(&led, (uint64_t)parity * data); free(coefs); }
    if (bitmap) { led_sub(&led, bitmap_bytes); free(bitmap); }
    return rc;
}
