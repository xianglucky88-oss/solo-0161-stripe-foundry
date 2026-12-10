// smoke.cpp — 验证原生入口可从 C++ 直接接入（extern "C" 头文件）。
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

#include "sf_windows.h"

int main()
{
    const uint32_t data = 8, parity = 4, width = 4096;
    std::vector<uint8_t> payload(1000);
    for (size_t i = 0; i < payload.size(); i++)
        payload[i] = static_cast<uint8_t>(i * 3 + 1);

    const uint64_t need = sf_manifest_size(data, parity, width, payload.size());
    if (need == 0) {
        std::fprintf(stderr, "smoke_cpp: manifest size failed\n");
        return 1;
    }

    const uint64_t stripes = 1;
    const uint64_t slots = data + parity;
    std::vector<uint8_t> backing(stripes * slots * width, 0);
    std::vector<sf_window_t> windows(slots);
    for (uint64_t i = 0; i < slots; i++) {
        windows[i].ptr = backing.data() + i * width;
        windows[i].len = width;
        windows[i].stripe = 0;
        windows[i].slot = static_cast<uint32_t>(i);
    }

    std::vector<char> manifest(need);
    uint64_t manifest_len = 0;
    sf_stats_t stats{};
    const int rc = sf_encode_windows(payload.data(), payload.size(), data, parity,
                                     width, windows.data(), windows.size(),
                                     SF_STAGING_LIMIT_8K, manifest.data(),
                                     manifest.size(), &manifest_len, &stats);
    if (rc != SF_OK || manifest_len != need) {
        std::fprintf(stderr, "smoke_cpp: encode failed: %s\n", sf_strerror(rc));
        return 1;
    }
    std::printf("smoke_cpp: ok, manifest %llu bytes, staging peak %llu bytes\n",
                (unsigned long long)manifest_len,
                (unsigned long long)stats.native_staging_peak);
    return 0;
}
