#pragma once

#ifdef __cplusplus
extern "C" {
#endif

void writeToNSLog(const char* msg);
void writeToNSLogFlood(const char* msg);
void refreshFile(const char* path);

#ifdef __cplusplus
}
#endif
