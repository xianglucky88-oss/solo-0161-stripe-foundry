/*
 * sha256.h — FIPS 180-4 SHA-256 流式实现，与 hashlib.sha256 逐字节一致。
 */
#ifndef SF_SHA256_H
#define SF_SHA256_H

#include <stdint.h>
#include <stddef.h>

typedef struct {
    uint32_t h[8];
    uint8_t buf[64];
    uint64_t total;   /* 已吸收的总字节数 */
    uint32_t buflen;  /* buf 中待处理字节数 */
} sf_sha256;

void sf_sha256_init(sf_sha256 *ctx);
void sf_sha256_update(sf_sha256 *ctx, const uint8_t *data, size_t len);
void sf_sha256_final(sf_sha256 *ctx, uint8_t out[32]);

#endif /* SF_SHA256_H */
