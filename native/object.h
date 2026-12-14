#pragma once
#include <stdint.h>

/* One xLua pool index. The optional borrowed receiver is never a second root. */
typedef struct XZObject {
    uint32_t magic;
    int index;
    void *receiver;
    const void *layout;
} XZObject;
#define XZ_OBJECT_MAGIC 0x004C5A01u
