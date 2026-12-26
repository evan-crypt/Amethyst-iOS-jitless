#import <UIKit/UIKit.h>

BOOL isJITLess(void);

BOOL hasCert(void);
void removeCert(void);
NSString *certInfo(void);

BOOL signLib(NSString *path);
void signDir(NSString *path);
BOOL testSign(void);

void askStoreCert(void);
void pickCert(UIViewController *vc);
BOOL openCertURL(NSURL *url);
