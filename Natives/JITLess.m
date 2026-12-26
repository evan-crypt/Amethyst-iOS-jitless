#import <Security/Security.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>

#import "JITLess.h"
#import "LauncherPreferences.h"
#import "external/zsign/signer.h"
#import "ios_uikit_bridge.h"
#import "utils.h"

#include <dlfcn.h>
#include <fcntl.h>
#include <mach-o/fat.h>
#include <mach-o/loader.h>
#include <sys/mman.h>
#include <sys/stat.h>

#define fm NSFileManager.defaultManager

static NSDictionary *cachedCert;
static BOOL certLoaded;

BOOL isJITLess(void) {
    return getPrefBool(@"java.jitless");
}

#pragma mark - Storage

static NSMutableDictionary *certQuery(void) {
    return @{
        (id)kSecClass: (id)kSecClassGenericPassword,
        (id)kSecAttrService: @"org.angelauramc.amethyst.cert",
        (id)kSecAttrAccount: @"signing"
    }.mutableCopy;
}

static NSDictionary *loadCert(void) {
    @synchronized (NSFileManager.class) {
        if (certLoaded) return cachedCert;
        NSMutableDictionary *query = certQuery();
        query[(id)kSecReturnData] = @YES;
        CFTypeRef data = NULL;
        OSStatus status = SecItemCopyMatching((__bridge CFDictionaryRef)query, &data);
        if (status == errSecSuccess) {
            cachedCert = [NSPropertyListSerialization propertyListWithData:(__bridge_transfer NSData *)data
                options:0 format:nil error:nil];
        } else if (status != errSecItemNotFound) {
            NSLog(@"[JITLess] Could not read certificate: %d", (int)status);
        }
        certLoaded = YES;
        return cachedCert;
    }
}

static OSStatus saveCert(NSData *data, NSString *pass) {
    NSDictionary *cert = @{@"data": data, @"pass": pass};
    removeCert();
    NSMutableDictionary *query = certQuery();
    query[(id)kSecAttrAccessible] = (id)kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly;
    query[(id)kSecValueData] = [NSPropertyListSerialization dataWithPropertyList:cert
        format:NSPropertyListBinaryFormat_v1_0 options:0 error:nil];
    OSStatus status = SecItemAdd((__bridge CFDictionaryRef)query, NULL);
    @synchronized (NSFileManager.class) {
        cachedCert = status == errSecSuccess ? cert : nil;
        certLoaded = YES;
    }
    return status;
}

BOOL hasCert(void) {
    return loadCert() != nil;
}

void removeCert(void) {
    SecItemDelete((__bridge CFDictionaryRef)certQuery());
    @synchronized (NSFileManager.class) {
        cachedCert = nil;
        certLoaded = YES;
    }
}

#pragma mark - Signing

static CertStatus (*pCheckCert)(const SignKey *key, time_t *expiry);
static bool (*pSignFile)(const SignKey *key, const char *path);

static BOOL loadSigner(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        void *lib = dlopen("@executable_path/Frameworks/libzsign.dylib", RTLD_LAZY);
        if (!lib) {
            NSLog(@"[JITLess] Could not load signer: %s", dlerror());
            return;
        }
        pCheckCert = dlsym(lib, "checkCert");
        pSignFile = dlsym(lib, "signFile");
    });
    return pCheckCert && pSignFile;
}

static NSData *loadProfile(void) {
    static NSData *profile;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        profile = [NSData dataWithContentsOfURL:
            [NSBundle.mainBundle URLForResource:@"embedded" withExtension:@"mobileprovision"]];
    });
    return profile;
}

static SignKey makeKey(NSData *cert, NSString *pass) {
    NSData *profile = loadProfile();
    return (SignKey){
        .cert = cert.bytes, .certSize = cert.length,
        .prov = profile.bytes, .provSize = profile.length,
        .pass = pass.UTF8String
    };
}

static BOOL isSliceSigned(int fd, const struct mach_header_64 *header, uint32_t offset) {
    const struct load_command *cmd = (void *)(header + 1);
    for (uint32_t i = 0; i < header->ncmds; i++) {
        if (cmd->cmd == LC_CODE_SIGNATURE) {
            const struct linkedit_data_command *sig = (void *)cmd;
            fsignatures_t blob = {
                .fs_file_start = offset,
                .fs_blob_start = (void *)(uintptr_t)sig->dataoff,
                .fs_blob_size = sig->datasize
            };
            if (fcntl(fd, F_ADDFILESIGS_RETURN, &blob) == -1) return NO;
            char message[512];
            fchecklv_t check = {
                .lv_file_start = offset,
                .lv_error_message_size = sizeof(message),
                .lv_error_message = message
            };
            return fcntl(fd, F_CHECK_LV, &check) != -1;
        }
        cmd = (void *)cmd + cmd->cmdsize;
    }
    return NO;
}

static BOOL isSigned(const char *path) {
    int fd = open(path, O_RDONLY);
    if (fd == -1) return NO;
    struct stat info;
    BOOL result = NO;
    if (fstat(fd, &info) == 0 && info.st_size > sizeof(struct mach_header_64)) {
        void *map = mmap(NULL, info.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
        if (map != MAP_FAILED) {
            uint32_t magic = *(uint32_t *)map;
            if (magic == MH_MAGIC_64) {
                result = isSliceSigned(fd, map, 0);
            } else if (magic == FAT_CIGAM) {
                struct fat_arch *arch = map + sizeof(struct fat_header);
                uint32_t count = OSSwapInt32(((struct fat_header *)map)->nfat_arch);
                for (uint32_t i = 0; i < count; i++, arch++) {
                    if (OSSwapInt32(arch->cputype) != CPU_TYPE_ARM64) continue;
                    uint32_t offset = OSSwapInt32(arch->offset);
                    result = isSliceSigned(fd, map + offset, offset);
                }
            }
            munmap(map, info.st_size);
        }
    }
    close(fd);
    return result;
}

BOOL signLib(NSString *path) {
    if (isSigned(path.UTF8String)) return YES;

    NSDictionary *cert = loadCert();
    if (!cert) {
        NSLog(@"[JITLess] No certificate, cannot sign %@", path.lastPathComponent);
        return NO;
    }
    if (!loadSigner()) return NO;

    static NSObject *lock;
    static dispatch_once_t once;
    dispatch_once(&once, ^{ lock = [NSObject new]; });
    @synchronized (lock) {
        if (isSigned(path.UTF8String)) return YES;
        // Work on a copy
        NSString *copy = [path stringByAppendingString:@".signing"];
        [fm removeItemAtPath:copy error:nil];
        NSError *error;
        if (![fm copyItemAtPath:path toPath:copy error:&error]) {
            NSLog(@"[JITLess] Could not copy %@: %@", path.lastPathComponent, error.localizedDescription);
            return NO;
        }
        chmod(copy.fileSystemRepresentation, 0755);
        PLPatchMachOPlatformForFile(copy.fileSystemRepresentation);
        SignKey key = makeKey(cert[@"data"], cert[@"pass"]);
        BOOL success = pSignFile(&key, copy.fileSystemRepresentation)
            && rename(copy.fileSystemRepresentation, path.fileSystemRepresentation) == 0;
        if (!success) [fm removeItemAtPath:copy error:nil];
        NSLog(@"[JITLess] %@ %@", success ? @"Signed" : @"Failed to sign", path.lastPathComponent);
        return success;
    }
}

void signDir(NSString *path) {
    for (NSString *file in [fm enumeratorAtPath:path]) {
        if ([file.pathExtension isEqualToString:@"dylib"]) {
            signLib([path stringByAppendingPathComponent:file]);
        }
    }
}

BOOL testSign(void) {
    NSDictionary *cert = loadCert();
    if (!cert || !loadSigner()) return NO;
    NSString *source = [NSBundle.mainBundle.bundlePath stringByAppendingPathComponent:@"Frameworks/libawt_xawt.dylib"];
    NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:
        [NSUUID.UUID.UUIDString stringByAppendingString:@".dylib"]];
    if (![fm copyItemAtPath:source toPath:path error:nil]) return NO;
    SignKey key = makeKey(cert[@"data"], cert[@"pass"]);
    BOOL success = pSignFile(&key, path.fileSystemRepresentation) && isSigned(path.fileSystemRepresentation);
    [fm removeItemAtPath:path error:nil];
    return success;
}

#pragma mark - Import

static NSString *dateText(time_t time) {
    return [NSDateFormatter localizedStringFromDate:[NSDate dateWithTimeIntervalSince1970:time]
        dateStyle:NSDateFormatterMediumStyle timeStyle:NSDateFormatterNoStyle];
}

static CertStatus readCert(NSData *data, NSString *pass, time_t *expiry) {
    SignKey key = makeKey(data, pass);
    return pCheckCert(&key, expiry);
}

NSString *certInfo(void) {
    NSDictionary *cert = loadCert();
    if (!cert) return localize(@"jitless.cert.none", nil);
    time_t expiry = 0;
    if (!loadSigner() || !loadProfile()) return localize(@"jitless.cert.unreadable", nil);
    switch (readCert(cert[@"data"], cert[@"pass"], &expiry)) {
        case CERT_OK: return [NSString stringWithFormat:localize(@"jitless.cert.valid", nil), dateText(expiry)];
        case CERT_EXPIRED: return localize(@"jitless.cert.expired", nil);
        case CERT_MISMATCH: return localize(@"jitless.cert.mismatch", nil);
        case CERT_UNREADABLE: return localize(@"jitless.cert.unreadable", nil);
    }
}

static void importCert(NSData *data, NSString *pass) {
    if (!loadSigner()) {
        showDialog(localize(@"Error", nil), localize(@"jitless.error.signer", nil));
        return;
    }
    if (!loadProfile()) {
        showDialog(localize(@"Error", nil), localize(@"jitless.error.profile", nil));
        return;
    }
    time_t expiry = 0;
    NSString *problem;
    switch (readCert(data, pass, &expiry)) {
        case CERT_OK: break;
        case CERT_EXPIRED: problem = @"jitless.cert.expired"; break;
        case CERT_MISMATCH: problem = @"jitless.cert.mismatch"; break;
        case CERT_UNREADABLE: problem = @"jitless.cert.unreadable"; break;
    }
    if (problem) {
        showDialog(localize(@"Error", nil), localize(problem, nil));
        return;
    }
    OSStatus status = saveCert(data, pass);
    if (status != errSecSuccess) {
        showDialog(localize(@"Error", nil), [NSString stringWithFormat:localize(@"jitless.error.keychain", nil), (int)status]);
        return;
    }
    if (!testSign()) {
        showDialog(localize(@"Error", nil), localize(@"jitless.error.test", nil));
        return;
    }
    setPrefBool(@"java.jitless", YES);
    [NSNotificationCenter.defaultCenter postNotificationName:@"CertChanged" object:nil];
    showDialog(localize(@"jitless.done.title", nil),
        [NSString stringWithFormat:localize(@"jitless.done.message", nil), dateText(expiry)]);
}

void askStoreCert(void) {
    NSString *callback = @"amethyst%3A%2F%2Fcertificate%3Fcert%3D%24%28BASE64_CERT%29%26password%3D%24%28PASSWORD%29";
    NSURL *url = [NSURL URLWithString:[@"sidestore://certificate?callback_template=" stringByAppendingString:callback]];
    [UIApplication.sharedApplication openURL:url options:@{} completionHandler:^(BOOL success) {
        if (!success) showDialog(localize(@"Error", nil), localize(@"jitless.error.sidestore", nil));
    }];
}

BOOL openCertURL(NSURL *url) {
    if (![url.scheme isEqualToString:@"amethyst"] || ![url.host isEqualToString:@"certificate"]) return NO;
    NSString *cert, *pass;
    for (NSURLQueryItem *item in [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO].queryItems) {
        if ([item.name isEqualToString:@"cert"]) cert = item.value;
        if ([item.name isEqualToString:@"password"]) pass = item.value;
    }
    // Some encode it twice
    cert = [cert.stringByRemovingPercentEncoding stringByReplacingOccurrencesOfString:@" " withString:@"+"];
    NSData *data = cert ? [[NSData alloc] initWithBase64EncodedString:cert
        options:NSDataBase64DecodingIgnoreUnknownCharacters] : nil;
    if (data.length && pass) {
        importCert(data, pass);
    } else {
        showDialog(localize(@"Error", nil), localize(@"jitless.error.url", nil));
    }
    return YES;
}

@interface CertPicker : NSObject<UIDocumentPickerDelegate>
@property(nonatomic, weak) UIViewController *host;
@end

@implementation CertPicker

- (void)documentPicker:(UIDocumentPickerViewController *)picker didPickDocumentsAtURLs:(NSArray<NSURL *> *)urls {
    NSData *data = [NSData dataWithContentsOfURL:urls.firstObject];
    if (!data) {
        showDialog(localize(@"Error", nil), localize(@"jitless.cert.unreadable", nil));
        return;
    }
    UIAlertController *alert = [UIAlertController alertControllerWithTitle:localize(@"jitless.password.title", nil)
        message:nil preferredStyle:UIAlertControllerStyleAlert];
    [alert addTextFieldWithConfigurationHandler:^(UITextField *field) {
        field.secureTextEntry = YES;
    }];
    [alert addAction:[UIAlertAction actionWithTitle:localize(@"Cancel", nil) style:UIAlertActionStyleCancel handler:nil]];
    [alert addAction:[UIAlertAction actionWithTitle:localize(@"OK", nil) style:UIAlertActionStyleDefault handler:^(id action) {
        importCert(data, alert.textFields.firstObject.text ?: @"");
    }]];
    [self.host presentViewController:alert animated:YES completion:nil];
}

@end

void pickCert(UIViewController *vc) {
    static CertPicker *delegate;
    delegate = [CertPicker new];
    delegate.host = vc;
    UTType *type = [UTType typeWithIdentifier:@"com.rsa.pkcs-12"] ?: UTTypeData;
    UIDocumentPickerViewController *picker = [[UIDocumentPickerViewController alloc]
        initForOpeningContentTypes:@[type] asCopy:YES];
    picker.delegate = delegate;
    [vc presentViewController:picker animated:YES completion:nil];
}
