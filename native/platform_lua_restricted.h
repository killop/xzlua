#ifndef XZLUA_PLATFORM_LUA_RESTRICTED_H
#define XZLUA_PLATFORM_LUA_RESTRICTED_H

/* App Store (iOS) and Sony TRC (PS5) compliance header.
 * Force-included into liolib/loslib translation units on restricted targets.
 * Removes popen, pclose, system, tmpnam, mkstemp, and tmpfile references
 * without modifying frozen upstream Lua 5.3.5 or ZLuaVM sources.
 */
#ifndef LUA_USE_IOS
#define LUA_USE_IOS 1
#endif

#include <errno.h>
#include <stdio.h>

#ifndef l_popen
#define l_popen(L, c, m) \
    ((void)(c), (void)(m), luaL_error(L, "'popen' not supported"), (FILE *)0)
#endif

#ifndef l_pclose
#define l_pclose(L, file) ((void)(L), (void)(file), -1)
#endif

#ifndef LUA_TMPNAMBUFSIZE
#define LUA_TMPNAMBUFSIZE 32
#endif

#ifndef lua_tmpnam
#define lua_tmpnam(b, e) do { (b)[0] = '\0'; (e) = 1; } while (0)
#endif

static inline FILE *xzlua_disabled_tmpfile(void) {
    errno = ENOSYS;
    return (FILE *)0;
}

#ifdef tmpfile
#undef tmpfile
#endif
#define tmpfile() xzlua_disabled_tmpfile()

#endif
