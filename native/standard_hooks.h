#pragma once
// Stock Lua provides these hooks in llimits.h. Only the main thread owns
// the host plan store. All coroutine lookups follow G(L)->mainthread.
struct lua_State;
struct global_State;
#ifdef __cplusplus
extern "C" {
#endif
void xzlua_sweep_text(struct global_State *);
int xzlua_try_member(struct lua_State *, const void *index, const void *object,
                     const void *key, void *value, int write);
void xzlua_state_open(struct lua_State *);
void xzlua_state_close(struct lua_State *);
void xzlua_udata_free(struct global_State *, void *);
#ifdef __cplusplus
}
#endif
#define luai_userstateopen(L) xzlua_state_open(L)
#define luai_userstateclose(L) xzlua_state_close(L)
