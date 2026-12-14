#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* The xLua CopyByValue header never contains a managed object pool slot. */
static inline int xzlua_is_packed(const void *memory, size_t bytes) {
    uint32_t header[2];
    if (!memory || bytes < sizeof(header)) return 0;
    memcpy(header,memory,sizeof(header));
    return header[0] == UINT32_MAX && header[1] == bytes - sizeof(header);
}
