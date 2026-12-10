/*
 * test_sf.c — 原生入口的自包含检查：
 *  SHA-256 标准向量、窗口合同校验、失败时窗口原样保留、两档结果一致、
 *  与旧 Python 路径生成的黄金清单逐字节一致。
 */
#include "sf_windows.h"
#include "../src/sha256.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int failures = 0;

#define CHECK(cond, msg) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, msg); \
        failures++; \
    } \
} while (0)

static void hex_of(const uint8_t *data, size_t len, char *out)
{
    static const char HEX[] = "0123456789abcdef";
    for (size_t i = 0; i < len; i++) {
        out[i * 2] = HEX[data[i] >> 4];
        out[i * 2 + 1] = HEX[data[i] & 15];
    }
    out[len * 2] = '\0';
}

static void test_sha256(void)
{
    sf_sha256 ctx;
    uint8_t digest[32];
    char hex[65];

    sf_sha256_init(&ctx);
    sf_sha256_final(&ctx, digest);
    hex_of(digest, 32, hex);
    CHECK(strcmp(hex, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855") == 0,
          "sha256 empty vector");

    sf_sha256_init(&ctx);
    sf_sha256_update(&ctx, (const uint8_t *)"abc", 3);
    sf_sha256_final(&ctx, digest);
    hex_of(digest, 32, hex);
    CHECK(strcmp(hex, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad") == 0,
          "sha256 abc vector");

    /* 分片更新与一次性更新一致（跨 64 字节边界） */
    {
        uint8_t data[200];
        uint8_t d2[32];
        for (int i = 0; i < 200; i++)
            data[i] = (uint8_t)(i * 7 + 1);
        sf_sha256_init(&ctx);
        sf_sha256_update(&ctx, data, 200);
        sf_sha256_final(&ctx, digest);
        sf_sha256_init(&ctx);
        sf_sha256_update(&ctx, data, 63);
        sf_sha256_update(&ctx, data + 63, 1);
        sf_sha256_update(&ctx, data + 64, 136);
        sf_sha256_final(&ctx, d2);
        CHECK(memcmp(digest, d2, 32) == 0, "sha256 split update");
    }
}

/* 旧 Python 路径对 payload = bytes(range(256))*3 + b"checkpoint"，
 * 布局 8x4x4096 的黄金清单（tools 生成，见 tests/golden）。 */
static const char GOLDEN_MANIFEST[] =
    "{\"hashes\":[[\"7f6f703ea1540620e349c9c1f369a3958a16a00b3d915651b22c4f79ddfae816\""
    ",\"034f619249926ea9d8e18f150dfeb682b9b12ed2569b1224a2faba49a5ea87df\""
    ",\"4b57c6573b0ffd79f4574b0bc9e494ee840aa2647480e8ec46a68d5bcee57928\""
    ",\"15df0ae62300a14f8b07ad338745e1fdae908e5be1e5678806eeca22dc6dc619\""
    ",\"c55c012664cd04f4591ad525700d06d8c4f37b9a833ec153ff9ba58c5cab4fb3\""
    ",\"6136eb1de13e6d2ab3a9eb70307cfe581323b2935f66fefeaaa720ef0965727d\""
    ",\"5b0ddd4284078ac11e78c288d538f6eac5e2da6964e1a62b6bc4908f26e6703c\""
    ",\"bb6b9928053d7378a15e826dbb6ff4dfaf1d16fdaf38183d972a998b15ef3f34\""
    ",\"fc843e02a4df944d95c18debd3c113c6c4dbcdfd17d05ac826c30f064351da1a\""
    ",\"ade4472fb2a7d0207bec86165bd2ce5ea1fb17c731a76352ef0c9551f6883529\""
    ",\"028702592f1682a5d43a31e6cb99d626a897e5c8eda7d82b3fb272d52124be4c\""
    ",\"e02ad8c83250f1f7af7984e630e6708f14ad3b522482271bf11f9c0130a30eb5\"]],"
    "\"layout\":[8,4,4096],"
    "\"payload_hash\":\"93ec005dd452e3015241a69d8ea826d7d01f3b02537daf908b37d73257c346ae\","
    "\"size\":778,\"version\":1}";

#define GOLDEN_SLOTS 12
#define GOLDEN_WIDTH 4096

static void make_payload(uint8_t *payload)
{
    for (int r = 0; r < 3; r++)
        for (int i = 0; i < 256; i++)
            payload[r * 256 + i] = (uint8_t)i;
    memcpy(payload + 768, "checkpoint", 10);
}

static void test_golden(void)
{
    uint8_t payload[778];
    uint8_t backing[GOLDEN_SLOTS * GOLDEN_WIDTH];
    sf_window_t windows[GOLDEN_SLOTS];
    char manifest[2048];
    uint64_t manifest_len = 0;
    sf_stats_t stats;
    int rc;

    make_payload(payload);
    memset(backing, 0xA5, sizeof(backing));
    for (uint32_t i = 0; i < GOLDEN_SLOTS; i++) {
        windows[i].ptr = backing + (uint64_t)i * GOLDEN_WIDTH;
        windows[i].len = GOLDEN_WIDTH;
        windows[i].stripe = 0;
        windows[i].slot = i;
    }

    CHECK(sf_manifest_size(8, 4, GOLDEN_WIDTH, 778) == sizeof(GOLDEN_MANIFEST) - 1,
          "manifest size matches golden length");

    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, &stats);
    CHECK(rc == SF_OK, "golden encode ok");
    CHECK(manifest_len == sizeof(GOLDEN_MANIFEST) - 1, "golden manifest length");
    CHECK(memcmp(manifest, GOLDEN_MANIFEST, sizeof(GOLDEN_MANIFEST) - 1) == 0,
          "golden manifest bytes");
    CHECK(stats.native_staging_peak <= SF_STAGING_LIMIT_8K, "staging within 8K tier");

    /* 数据槽内容 = 负载切片加零填充 */
    CHECK(memcmp(backing, payload, 778) == 0, "data shard prefix");
    CHECK(backing[778] == 0 && backing[GOLDEN_WIDTH - 1] == 0, "short tail zero padding");
}

static void test_tiers_agree(void)
{
    uint8_t payload[778];
    uint8_t buf_a[GOLDEN_SLOTS * GOLDEN_WIDTH], buf_b[GOLDEN_SLOTS * GOLDEN_WIDTH];
    sf_window_t wa[GOLDEN_SLOTS], wb[GOLDEN_SLOTS];
    char ma[2048], mb[2048];
    uint64_t la = 0, lb = 0;
    sf_stats_t sa, sb;

    make_payload(payload);
    memset(buf_a, 0x11, sizeof(buf_a));
    memset(buf_b, 0x22, sizeof(buf_b));
    for (uint32_t i = 0; i < GOLDEN_SLOTS; i++) {
        wa[i].ptr = buf_a + (uint64_t)i * GOLDEN_WIDTH;
        wa[i].len = GOLDEN_WIDTH;
        wa[i].stripe = 0;
        wa[i].slot = i;
        wb[i] = wa[i];
        wb[i].ptr = buf_b + (uint64_t)i * GOLDEN_WIDTH;
    }
    CHECK(sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                            wa, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                            ma, sizeof(ma), &la, &sa) == SF_OK, "tier 8k ok");
    CHECK(sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                            wb, GOLDEN_SLOTS, SF_STAGING_LIMIT_32K,
                            mb, sizeof(mb), &lb, &sb) == SF_OK, "tier 32k ok");
    CHECK(la == lb && memcmp(ma, mb, la) == 0, "tiers same manifest");
    CHECK(memcmp(buf_a, buf_b, sizeof(buf_a)) == 0, "tiers same window bytes");
    CHECK(sa.native_staging_peak <= SF_STAGING_LIMIT_8K, "8k tier peak");
    CHECK(sb.native_staging_peak <= SF_STAGING_LIMIT_32K, "32k tier peak");
}

/* 任一窗口无效（含最后一个）时全部窗口原样保留。 */
static void test_invalid_window_preserved(int break_last)
{
    uint8_t payload[778];
    uint8_t backing[GOLDEN_SLOTS * GOLDEN_WIDTH];
    uint8_t before[GOLDEN_SLOTS * GOLDEN_WIDTH];
    sf_window_t windows[GOLDEN_SLOTS];
    char manifest[2048];
    uint64_t manifest_len = 0;
    int rc;
    uint32_t victim = break_last ? GOLDEN_SLOTS - 1 : 2;

    make_payload(payload);
    for (uint64_t i = 0; i < sizeof(backing); i++)
        backing[i] = (uint8_t)(i * 31 + 7);
    memcpy(before, backing, sizeof(backing));
    for (uint32_t i = 0; i < GOLDEN_SLOTS; i++) {
        windows[i].ptr = backing + (uint64_t)i * GOLDEN_WIDTH;
        windows[i].len = GOLDEN_WIDTH;
        windows[i].stripe = 0;
        windows[i].slot = i;
    }
    windows[victim].len = GOLDEN_WIDTH - 1; /* 等宽合同被破坏 */

    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_WINDOW_INVALID, "invalid window rejected");
    CHECK(memcmp(backing, before, sizeof(backing)) == 0, "windows preserved on error");
    CHECK(manifest_len == 0, "no manifest on error");
}

static void test_window_contract(void)
{
    uint8_t payload[778];
    uint8_t backing[GOLDEN_SLOTS * GOLDEN_WIDTH];
    sf_window_t windows[GOLDEN_SLOTS];
    char manifest[2048];
    uint64_t manifest_len = 0;
    int rc;

    make_payload(payload);
    memset(backing, 0, sizeof(backing));
    for (uint32_t i = 0; i < GOLDEN_SLOTS; i++) {
        windows[i].ptr = backing + (uint64_t)i * GOLDEN_WIDTH;
        windows[i].len = GOLDEN_WIDTH;
        windows[i].stripe = 0;
        windows[i].slot = i;
    }

    /* 相邻窗口（同一缓冲首尾相接）可用 */
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_OK, "adjacent windows accepted");

    /* 重叠窗口被拒绝 */
    windows[3].ptr = backing + GOLDEN_WIDTH + 10;
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_WINDOW_INVALID, "overlapping windows rejected");
    windows[3].ptr = backing + 3 * (uint64_t)GOLDEN_WIDTH;

    /* 重复坐标被拒绝 */
    windows[5].slot = 4;
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_WINDOW_INVALID, "duplicate coordinate rejected");
    windows[5].slot = 5;

    /* 坐标越界被拒绝 */
    windows[5].slot = GOLDEN_SLOTS;
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_WINDOW_INVALID, "out of range coordinate rejected");
    windows[5].slot = 5;

    /* 空指针窗口被拒绝 */
    windows[7].ptr = NULL;
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_WINDOW_INVALID, "null window rejected");
    windows[7].ptr = backing + 7 * (uint64_t)GOLDEN_WIDTH;

    /* 窗口数不符被拒绝 */
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS - 1, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_WINDOW_COUNT, "window count mismatch rejected");

    /* 暂存预算不足被拒绝，且未写入 */
    memset(backing, 0x5A, sizeof(backing));
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, 512,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_STAGING, "tiny staging budget rejected");
    CHECK(backing[0] == 0x5A && backing[sizeof(backing) - 1] == 0x5A,
          "nothing written on staging error");

    /* 清单容量不足被拒绝 */
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, 10, &manifest_len, NULL);
    CHECK(rc == SF_ERR_MANIFEST_CAPACITY, "small manifest capacity rejected");

    /* 布局越界被拒绝 */
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, 65536 + 1,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_LAYOUT, "oversized width rejected");

    /* 负载超出旧归档限制被拒绝 */
    rc = sf_encode_windows(payload, 4ull * 1024 * 1024 + 1, 1, 1, 1,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_ERR_BUDGET, "oversized archive rejected");
}

static void test_shuffled_coordinates(void)
{
    uint8_t payload[778];
    uint8_t backing[GOLDEN_SLOTS * GOLDEN_WIDTH];
    sf_window_t windows[GOLDEN_SLOTS];
    char manifest[2048];
    uint64_t manifest_len = 0;
    int rc;

    make_payload(payload);
    memset(backing, 0, sizeof(backing));
    /* 坐标乱序给出，结果须与顺序给出一致 */
    for (uint32_t i = 0; i < GOLDEN_SLOTS; i++) {
        uint32_t slot = (i * 5 + 3) % GOLDEN_SLOTS;
        windows[i].ptr = backing + (uint64_t)slot * GOLDEN_WIDTH;
        windows[i].len = GOLDEN_WIDTH;
        windows[i].stripe = 0;
        windows[i].slot = slot;
    }
    rc = sf_encode_windows(payload, sizeof(payload), 8, 4, GOLDEN_WIDTH,
                           windows, GOLDEN_SLOTS, SF_STAGING_LIMIT_8K,
                           manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_OK, "shuffled coordinates ok");
    CHECK(manifest_len == sizeof(GOLDEN_MANIFEST) - 1 &&
          memcmp(manifest, GOLDEN_MANIFEST, sizeof(GOLDEN_MANIFEST) - 1) == 0,
          "shuffled coordinates same manifest");
}

static void test_empty_payload(void)
{
    char manifest[256];
    uint64_t manifest_len = 0;
    int rc = sf_encode_windows(NULL, 0, 8, 4, GOLDEN_WIDTH,
                               NULL, 0, SF_STAGING_LIMIT_8K,
                               manifest, sizeof(manifest), &manifest_len, NULL);
    CHECK(rc == SF_OK, "empty payload ok");
    CHECK(manifest_len == sf_manifest_size(8, 4, GOLDEN_WIDTH, 0), "empty size");
    CHECK(strncmp(manifest, "{\"hashes\":[]", 12) == 0, "empty hashes");
}

int main(void)
{
    test_sha256();
    test_golden();
    test_tiers_agree();
    test_invalid_window_preserved(0);
    test_invalid_window_preserved(1);
    test_window_contract();
    test_shuffled_coordinates();
    test_empty_payload();
    if (failures) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    puts("test_sf: all checks passed");
    return 0;
}
