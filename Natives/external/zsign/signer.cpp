#include "signer.h"
#include "common/common.h"
#include "openssl.h"
#include "macho.h"
#include "Utils.hpp"

#include <copyfile.h>
#include <OpenSSL/x509.h>

void writeToNSLog(const char *msg) {
    printf("[Signer] %s", msg);
}

void writeToNSLogFlood(const char *msg) {
}

void refreshFile(const char *path) {
    // Drops cached hash
    string tmp = string(path) + ".tmp";
    if (copyfile(path, tmp.c_str(), NULL, COPYFILE_ALL) == 0) {
        rename(tmp.c_str(), path);
    }
}

static bool loadKey(ZSignAsset &asset, const SignKey *key) {
    return asset.InitSimple(key->cert, (int)key->certSize, key->prov, (int)key->provSize, key->pass);
}

static bool inProfile(ZSignAsset &asset, const SignKey *key) {
    string text;
    jvalue prov;
    if (!asset.GetCMSContent2(key->prov, (int)key->provSize, text) || !prov.read_plist(text)) {
        return false;
    }
    jvalue &certs = prov["DeveloperCertificates"];
    for (size_t i = 0; i < certs.size(); i++) {
        string der = certs[i].as_data();
        const unsigned char *ptr = (const unsigned char *)der.data();
        X509 *cert = d2i_X509(NULL, &ptr, (long)der.size());
        bool same = cert && X509_cmp(cert, (X509 *)asset.m_x509Cert) == 0;
        X509_free(cert);
        if (same) return true;
    }
    return false;
}

CertStatus checkCert(const SignKey *key, time_t *expiry) {
    ZSignAsset asset;
    if (!loadKey(asset, key)) return CERT_UNREADABLE;

    const ASN1_TIME *end = X509_get0_notAfter((X509 *)asset.m_x509Cert);
    struct tm when = {};
    if (ASN1_TIME_to_tm(end, &when)) *expiry = timegm(&when);
    if (X509_cmp_current_time(end) < 0) return CERT_EXPIRED;
    return inProfile(asset, key) ? CERT_OK : CERT_MISMATCH;
}

bool signFile(const SignKey *key, const char *path) {
    static ZSignAsset asset;
    static string loaded;
    string cert((const char *)key->cert, key->certSize);
    if (loaded != cert) {
        asset = ZSignAsset();
        if (!loadKey(asset, key)) return false;
        loaded = cert;
    }
    ZMachO macho;
    if (!macho.Init(path)) return false;
    return macho.Sign(&asset, true, "", "", "", "");
}
