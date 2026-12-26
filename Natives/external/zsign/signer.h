#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <time.h>

typedef struct {
    const void *cert;
    size_t certSize;
    const void *prov;
    size_t provSize;
    const char *pass;
} SignKey;

typedef enum {
    CERT_OK,
    CERT_UNREADABLE,
    CERT_MISMATCH,
    CERT_EXPIRED,
} CertStatus;

#ifdef __cplusplus
extern "C" {
#endif

__attribute__((visibility("default"))) CertStatus checkCert(const SignKey *key, time_t *expiry);
__attribute__((visibility("default"))) bool signFile(const SignKey *key, const char *path);

#ifdef __cplusplus
}
#endif
