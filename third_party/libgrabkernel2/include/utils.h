#ifndef utils_h
#define utils_h

#include <Foundation/Foundation.h>
#include <stdio.h>

#define LIBGRABKERNEL2_USE_LOG_PREFIX 1

#if LIBGRABKERNEL2_USE_LOG_PREFIX
#define LOG_PREFIX "libgrabkernel2: "
#else
#define LOG_PREFIX ""
#endif

// Optional sink for host diagnostics. The iOS app installs a hook so these
// messages land in its transcript instead of disappearing into stdout.
extern void (*libgrabkernel2_log_hook)(const char *line);

#define LOG(fmt, ...) do { \
    char _log_buffer[1024]; \
    snprintf(_log_buffer, sizeof(_log_buffer), LOG_PREFIX fmt, ##__VA_ARGS__); \
    fputs(_log_buffer, stdout); \
    if (libgrabkernel2_log_hook) libgrabkernel2_log_hook(_log_buffer); \
} while (0)

#define ERRLOG(fmt, ...) LOG("ERROR: " fmt, ##__VA_ARGS__)

#ifdef DEBUG
#define DBGLOG(fmt, ...) LOG("DEBUG: " fmt, ##__VA_ARGS__)
#else
#define DBGLOG(fmt, ...)
#endif

NSString *getOsStr(void);
NSString *getBuild(void);
NSString *getModelIdentifier(void);
NSString *getBoardconfig(void);

#endif /* utils_h */

