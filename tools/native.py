"""Build the xLua API against the selected VM for Win64, macOS, Android, iOS, or PS5."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import binary_gates

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT/'native'
TARGETS = ('win64', 'macos-universal', 'android-arm64', 'android-x86_64', 'ios-arm64', 'ps5')
RESTRICTED_LUA_FILES = {'liolib.c', 'liolib.cpp', 'loslib.c', 'loslib.cpp'}
COMPAT51_DEFS = (
    'XZLUA_COMPAT_5_1',
    'LUA_COMPAT_UNPACK',
    'LUA_COMPAT_LOADERS',
    'LUA_COMPAT_LOG10',
    'LUA_COMPAT_LOADSTRING',
    'LUA_COMPAT_MAXN',
    'LUA_COMPAT_MATHLIB',
)

HOT_NAMES = {
    'lvm.cpp', 'lvm.c', 'ldo.cpp', 'ldo.c', 'ltable.cpp', 'ltable.c',
    'lgc.cpp', 'lgc.c', 'lapi.cpp', 'lapi.c', 'lstring.cpp', 'lstring.c',
    'lobject.cpp', 'lobject.c', 'ltm.cpp', 'ltm.c', 'lfunc.cpp', 'lfunc.c',
    'host.cpp', 'layout.cpp', 'xz_alloc.cpp', 'zlua_fastmt.cpp', 'zlua_jit.cpp', 'zlua_jit_x64.cpp',
    'zlua_jit_arm64.cpp', 'standard.cpp',
}


def setup_compiler():
    if shutil.which('cl.exe') and os.environ.get('VSCMD_ARG_TGT_ARCH') == 'x64':
        return
    vswhere = Path(os.environ['ProgramFiles(x86)'])/'Microsoft Visual Studio/Installer/vswhere.exe'
    location = subprocess.check_output([
        vswhere, '-latest', '-products', '*', '-requires', 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64',
        '-property', 'installationPath', '-utf8'
    ], encoding='utf-8-sig').strip()
    setup = Path(location)/'VC/Auxiliary/Build/vcvars64.bat'
    if not setup.is_file():
        raise RuntimeError('MSVC x64 tools unavailable')
    data = subprocess.check_output(f'cmd.exe /d /u /s /c ""{setup}" >nul && set"', encoding='utf-16-le')
    os.environ.update(line.split('=', 1) for line in data.splitlines() if '=' in line and not line.startswith('='))


def find_ndk(explicit=None):
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    for var in ('ANDROID_NDK_HOME', 'ANDROID_NDK_ROOT', 'NDK_HOME'):
        val = os.environ.get(var)
        if val:
            candidates.append(Path(val))
    hub = Path(r'C:\Program Files\Unity\Hub\Editor')
    if hub.is_dir():
        for editor in sorted(hub.iterdir(), reverse=True):
            candidates.append(editor/'Editor/Data/PlaybackEngines/AndroidPlayer/NDK')
    for root in candidates:
        prebuilt = root/'toolchains/llvm/prebuilt'
        if prebuilt.is_dir():
            for host in prebuilt.iterdir():
                cc = host/'bin/aarch64-linux-android21-clang.cmd'
                if not cc.is_file():
                    cc = host/'bin/aarch64-linux-android21-clang'
                if cc.is_file():
                    return root, host/'bin'
    raise RuntimeError('Android NDK (aarch64-linux-android21-clang) not found; pass --ndk or set ANDROID_NDK_HOME')


def find_prospero_sdk(explicit=None):
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    for var in ('SCE_PROSPERO_SDK_DIR', 'PROSPERO_ROOT'):
        val = os.environ.get(var)
        if val:
            candidates.append(Path(val))
    exe = '.exe' if os.name == 'nt' else ''
    for root in candidates:
        bin_dir = root/'host_tools/bin'
        if (bin_dir/('prospero-clang'+exe)).is_file():
            return root, bin_dir
    raise RuntimeError('Sony Prospero SDK (prospero-clang) not found; set SCE_PROSPERO_SDK_DIR or pass --sdk')


def standard_lua():
    source = ROOT/'vendor/lua-5.3.5'
    manifest = json.loads((ROOT/'baselines/lua53.json').read_text('utf8'))
    files = sorted(source.iterdir())
    digest = hashlib.sha256(b''.join(p.name.encode()+b'\0'+hashlib.sha256(p.read_bytes()).digest()
                                    for p in files)).hexdigest()
    if digest != manifest['sha256']:
        raise ValueError('standard Lua source mismatch')
    template = (source/'luaconf.h.in').read_text('utf8')
    config = template.replace('#cmakedefine LUA_IDSIZE\t@LUA_IDSIZE@', '#define LUA_IDSIZE 60')
    if config == template:
        raise ValueError('unexpected Lua configuration')
    return source, config


def standard_sources(out, *, compat51=False):
    source, config = standard_lua()
    (out/'luaconf.h').write_text(config, encoding='utf8', newline='\n')
    # Keep the pinned source tree immutable. Share the exact xLua finalizer
    # guard at dequeue, without changing Lua's queue or collection schedule.
    gc = (source/'lgc.c').read_text('utf8')
    anchor = '  tm = luaT_gettmbyobj(L, &v, TM_GC);'
    if gc.count(anchor) != 1:
        raise ValueError('unexpected Lua finalizer')
    gc = gc.replace(anchor, anchor+'\n  if (xzlua_finish_packed(L,tm,&v)) return;')
    sweep = '  luaS_clearcache(g);'
    if gc.count(sweep) != 1:
        raise ValueError('unexpected Lua cache sweep')
    gc = gc.replace(sweep, '  xzlua_sweep_text(g);\n'+sweep)
    free_ud = '    case LUA_TUSERDATA: luaM_freemem(L, o, sizeudata(gco2u(o))); break;'
    if gc.count(free_ud) != 1:
        raise ValueError('unexpected Lua userdata free')
    gc = gc.replace(
        free_ud,
        '    case LUA_TUSERDATA: xzlua_udata_free(G(L), gco2u(o)); luaM_freemem(L, o, sizeudata(gco2u(o))); break;',
    )
    hook = '#include "ltm.h"'
    if gc.count(hook) != 1:
        raise ValueError('unexpected Lua collector headers')
    gc = gc.replace(hook, hook+'\n#include "finalizer.h"')
    (out/'lgc.c').write_text(gc, encoding='utf8', newline='\n')
    vm = standard_dispatch((source/'lvm.c').read_text('utf8'))
    if compat51:
        vm = patch_compat51_lvm(vm)
    (out/'lvm.c').write_text(vm, encoding='utf8', newline='\n')
    lobj = patch_safe_shr_object((source/'lobject.c').read_text('utf8'))
    (out/'lobject.c').write_text(lobj, encoding='utf8', newline='\n')
    laux = patch_slab_newstate((source/'lauxlib.c').read_text('utf8'))
    if compat51:
        laux = patch_compat51_lauxlib(laux)
    (out/'lauxlib.c').write_text(laux, encoding='utf8', newline='\n')
    staged_names = {'lgc.c', 'lvm.c', 'lobject.c', 'lauxlib.c'}
    if compat51:
        (out/'ltablib.c').write_text(patch_compat51_ltablib((source/'ltablib.c').read_text('utf8')), encoding='utf8', newline='\n')
        (out/'linit.c').write_text(patch_compat51_linit((source/'linit.c').read_text('utf8'), is_cpp=False), encoding='utf8', newline='\n')
        staged_names.update(('ltablib.c', 'linit.c'))
    return source, [out/p.name if p.name in staged_names else p for p in sorted(source.glob('*.c'))]


def patch_slab_newstate(src):
    """Route stock Lua 5.3.5 luaL_newstate() through XZLua's single-thread Slab allocator (Handoff #13)."""
    inc = '#include "lauxlib.h"'
    if src.count(inc) != 1:
        raise ValueError('unexpected lauxlib.c include')
    src = src.replace(inc, inc + '\n#include "xz_alloc.h"', 1)
    old = (
        'static void *l_alloc (void *ud, void *ptr, size_t osize, size_t nsize) {\n'
        '  (void)ud; (void)osize;  /* not used */\n'
        '  if (nsize == 0) {\n'
        '    free(ptr);\n'
        '    return NULL;\n'
        '  }\n'
        '  else\n'
        '    return realloc(ptr, nsize);\n'
        '}\n'
        '\n'
        '\n'
        'static int panic (lua_State *L) {\n'
        '  lua_writestringerror("PANIC: unprotected error in call to Lua API (%s)\\n",\n'
        '                        lua_tostring(L, -1));\n'
        '  return 0;  /* return to Lua to abort */\n'
        '}\n'
        '\n'
        '\n'
        'LUALIB_API lua_State *luaL_newstate (void) {\n'
        '  lua_State *L = lua_newstate(l_alloc, NULL);\n'
        '  if (L) lua_atpanic(L, &panic);\n'
        '  return L;\n'
        '}'
    )
    new = (
        'static int panic (lua_State *L) {\n'
        '  lua_writestringerror("PANIC: unprotected error in call to Lua API (%s)\\n",\n'
        '                        lua_tostring(L, -1));\n'
        '  return 0;  /* return to Lua to abort */\n'
        '}\n'
        '\n'
        '\n'
        'LUALIB_API lua_State *luaL_newstate (void) {\n'
        '  lua_State *L = xzlua_newstate();\n'
        '  if (L) lua_atpanic(L, &panic);\n'
        '  return L;\n'
        '}'
    )
    if src.count(old) != 1:
        raise ValueError('unexpected lauxlib.c luaL_newstate')
    return src.replace(old, new, 1)


def patch_safe_shr_object(src):
    """Avoid signed integer negation UB on LUA_MININTEGER in constant-folded right shifts."""
    old = '    case LUA_OPSHR: return luaV_shiftl(v1, -v2);'
    new = '    case LUA_OPSHR: return luaV_shiftl(v1, intop(-, 0, v2));'
    if src.count(old) != 1:
        raise ValueError('unexpected lobject LUA_OPSHR')
    return src.replace(old, new)


def standard_dispatch(vm):
    """Connect the shared dispatch edges to stock Lua without changing opcodes."""
    def replace_once(text, old, new):
        if text.count(old) != 1:
            raise ValueError('unexpected Lua dispatch: '+old)
        return text.replace(old, new)

    vm = replace_once(vm, '#include "lvm.h"', '#include "lvm.h"\n#include "arithmetic.h"')
    # Allow zero-upvalue stateless closures (e.g. event callbacks) to populate
    # p->cache safely even when Proto *p is black during incremental GC.
    vm = replace_once(
        vm,
        '  if (!isblack(p))  /* cache will not break GC invariant? */\n'
        '    p->cache = ncl;  /* save it on cache for reuse */',
        '  if (!isblack(p))  /* cache will not break GC invariant? */\n'
        '    p->cache = ncl;  /* save it on cache for reuse */\n'
        '  else if (p->sizeupvalues == 0) {\n'
        '    p->cache = ncl;\n'
        '    luaC_objbarrier(L, p, ncl);\n'
        '  }',
    )
    # Avoid building an intermediate Lua C frame only for nonallocating
    # xLua table/field hits. A miss continues in luaV_finishget/finishset.
    get = '      tm = luaT_gettmbyobj(L, t, TM_INDEX);'
    put = '      if (ttisnil(tm = luaT_gettmbyobj(L, t, TM_NEWINDEX)))'
    for site, write in ((get, 0), (put, 1)):
        lookup = '      tm = luaT_gettmbyobj(L, t, TM_NEWINDEX);' if write else get
        hit = ('\n      if (ttisfulluserdata(t) && ttisshrstring(key) && ttisCclosure(tm) &&'
               '\n          !L->hookmask && xzlua_try_member(L, clCvalue(tm), t, key, val, %d)) return;' % write)
        vm = replace_once(vm, site, lookup + hit + ('\n      if (ttisnil(tm))' if write else ''))
    vm = replace_once(
        vm,
        '          setivalue(ra, luaV_shiftl(ib, -ic));',
        '          setivalue(ra, luaV_shiftl(ib, intop(-, 0, ic)));',
    )
    vm = replace_once(vm, '    vmfetch();\n    vmdispatch', '    vmfetch();\n  xz_dispatch:\n    vmdispatch')
    for op in ('ADD', 'SUB', 'CALL', 'RETURN', 'FORLOOP'):
        label = 'loop' if op == 'FORLOOP' else op.lower()
        case = '      vmcase(OP_'+op+')'
        vm = replace_once(vm, case+' {', case+'\n      xz_'+label+': {')
    for chain, ops in [('TERM', ('MUL', 'DIV', 'IDIV', 'MOD')), ('SUM', ('ADD', 'SUB'))]:
        for op in ops:
            start = vm.index('      vmcase(OP_'+op+')')
            end = vm.index('      vmcase(', start+1)
            body = replace_once(vm[start:end], 'vmbreak;', f'XZ_FINISH_{chain}();')
            vm = vm[:start]+body+vm[end:]
    return vm


def zluavm_dispatch(vm):
    """Apply build-time ZLuaVM alignment patches without altering frozen native/zluavm/."""
    def replace_once(text, old, new):
        if text.count(old) != 1:
            raise ValueError('unexpected ZLuaVM dispatch: ' + old)
        return text.replace(old, new)

    for hdr in ('arithmetic.h', 'packed.h', 'frame.h', 'elements.h'):
        vm = replace_once(vm, f'#include "../{hdr}"', f'#include "{hdr}"')

    vm = replace_once(
        vm,
        '#include "lvm.h"\n',
        '#include "lvm.h"\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        'typedef struct ZLuaBaseFns {\n'
        '  lua_CFunction fn_type;\n'
        '  lua_CFunction fn_rawget;\n'
        '  lua_CFunction fn_pairs;\n'
        '  lua_CFunction fn_ipairs;\n'
        '  lua_CFunction fn_getmetatable;\n'
        '  lua_CFunction fn_next;\n'
        '  lua_CFunction fn_ipairsaux;\n'
        '} ZLuaBaseFns;\n'
        'extern "C" const ZLuaBaseFns *zlua_base_fns(void);\n'
        'typedef struct ZLuaMathFns {\n'
        '  lua_CFunction fn_floor;\n'
        '  lua_CFunction fn_ceil;\n'
        '  lua_CFunction fn_abs;\n'
        '  lua_CFunction fn_sqrt;\n'
        '  lua_CFunction fn_min;\n'
        '  lua_CFunction fn_max;\n'
        '} ZLuaMathFns;\n'
        'extern "C" const ZLuaMathFns *zlua_math_fns(void);\n'
        '#endif\n'
        '#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC\n'
        'extern "C" void xzlua_zvec_finishset(lua_State *L, const TValue *tm, const TValue *t, TValue *key, StkId val);\n'
        '#endif\n',
    )

    # 1. Align 0-upvalue stateless closure cache write barrier with D+ (stock Lua).
    vm = replace_once(
        vm,
        '  if (!isblack(p))  /* cache will not break GC invariant? */\n'
        '    p->cache = ncl;  /* save it on cache for reuse */',
        '  if (!isblack(p))  /* cache will not break GC invariant? */\n'
        '    p->cache = ncl;  /* save it on cache for reuse */\n'
        '  else if (p->sizeupvalues == 0) {\n'
        '    p->cache = ncl;\n'
        '    luaC_objbarrier(L, p, ncl);\n'
        '  }',
    )

    # 2. Respect L->hookmask (EmmyLua / LuaPanda / debug.sethook) on all VM IC hit paths
    #    for full hook-parity with D+ (stock Lua) and Editor Mono.
    vm = replace_once(
        vm,
        'if (ZLUA_VM_LIKELY(ic->epoch == curEpoch && zlua_ic_try_get(L, ic, upval, rc, ra))) {',
        'if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == curEpoch && zlua_ic_try_get(L, ic, upval, rc, ra))) {',
    )
    vm = replace_once(
        vm,
        'if (ZLUA_VM_LIKELY(ic->epoch == curEpoch && zlua_ic_try_get(L, ic, rb, rc, ra))) {',
        'if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == curEpoch)) {\n'
        '            if (ic->kind == ZLUA_IC_LUA_TABLE_SLOT && ttistable(rb) &&\n'
        '                ic->ptrA == hvalue(rb) && ic->u32A == hvalue(rb)->zlua_shape_ver) {\n'
        '              const TValue *sv = (const TValue *)ic->ptrB;\n'
        '              if (ZLUA_VM_LIKELY(!ttisnil(sv))) { setobj2s(L, ra, sv); goto xz_read; }\n'
        '            }\n'
        '            else if (ic->kind == ZLUA_IC_LUA_TABLE_HINT && ttistable(rb)) {\n'
        '              const Table *h = hvalue(rb);\n'
        '              if (ZLUA_VM_LIKELY(!(h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH))) {\n'
        '                const Node *n = &h->node[ic->u32A & ((1u << h->lsizenode) - 1u)];\n'
        '                if (ZLUA_VM_LIKELY(ttisshrstring(gkey(n)) && tsvalue(gkey(n)) == (const TString *)ic->ptrE && !ttisnil(gval(n)))) {\n'
        '                  setobj2s(L, ra, gval(n));\n'
        '                  goto xz_read;\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '          }\n'
        '          if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == curEpoch && zlua_ic_try_get(L, ic, rb, rc, ra))) {',
    )
    vm = replace_once(
        vm,
        'if (ZLUA_VM_LIKELY(ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, upval, rb, rc))) {',
        'if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, upval, rb, rc))) {',
    )
    vm = replace_once(
        vm,
        'if (ZLUA_VM_LIKELY(ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, ra, rb, rc))) {',
        'if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, ra, rb, rc))) {',
    )
    vm = replace_once(
        vm,
        'if (ZLUA_VM_LIKELY(ic->epoch == curEpoch && ic->kind == ZLUA_IC_OBJ_METHOD &&',
        'if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == curEpoch && ic->kind == ZLUA_IC_OBJ_METHOD &&',
    )
    # 2b. Respect L->hookmask on inline-vector read/arithmetic fast paths and
    #     support Vector2/Vector3 integer indexers (v[0..2] / v[0..2] = val) in-place.
    vm = replace_once(
        vm,
        '          if (mt != NULL && zlua_ic_dispatchable(mt) && ttisshrstring(key) && tsvalue(key)->shrlen == 1) {\n'
        '            const uint8_t ch = (uint8_t)getstr(tsvalue(key))[0];\n'
        '            if (ch != 0) {\n'
        '              const int dims = G(L)->zlua_vtypes[vid].dims;\n'
        '              if (ch == G(L)->zlua_vtypes[vid].fieldChar[0]) { setfltvalue(val, (lua_Number)t->value_.v2.x); return; }\n'
        '              if (ch == G(L)->zlua_vtypes[vid].fieldChar[1]) { setfltvalue(val, (lua_Number)t->value_.v2.y); return; }\n'
        '              if (dims == 3 && ch == G(L)->zlua_vtypes[vid].fieldChar[2]) { setfltvalue(val, (lua_Number)t->z_); return; }\n'
        '            }\n'
        '          }',
        '          if (!L->hookmask && mt != NULL && zlua_ic_dispatchable(mt)) {\n'
        '            const int dims = G(L)->zlua_vtypes[vid].dims;\n'
        '            if (ttisshrstring(key) && tsvalue(key)->shrlen == 1) {\n'
        '              const uint8_t ch = (uint8_t)getstr(tsvalue(key))[0];\n'
        '              if (ch != 0) {\n'
        '                if (ch == G(L)->zlua_vtypes[vid].fieldChar[0]) { setfltvalue(val, (lua_Number)t->value_.v2.x); return; }\n'
        '                if (ch == G(L)->zlua_vtypes[vid].fieldChar[1]) { setfltvalue(val, (lua_Number)t->value_.v2.y); return; }\n'
        '                if (dims == 3 && ch == G(L)->zlua_vtypes[vid].fieldChar[2]) { setfltvalue(val, (lua_Number)t->z_); return; }\n'
        '              }\n'
        '            }\n'
        '            else if (ttisnumber(key)) {\n'
        '              lua_Integer idx;\n'
        '              if (tointeger(key, &idx)) {\n'
        '                if (idx == 0) { setfltvalue(val, (lua_Number)t->value_.v2.x); return; }\n'
        '                if (idx == 1) { setfltvalue(val, (lua_Number)t->value_.v2.y); return; }\n'
        '                if (dims == 3 && idx == 2) { setfltvalue(val, (lua_Number)t->z_); return; }\n'
        '              }\n'
        '            }\n'
        '          }',
    )
    vm = replace_once(
        vm,
        '          if (mt != NULL && zlua_ic_dispatchable(mt) && ttisshrstring(key) && tsvalue(key)->shrlen == 1) {\n'
        '            const uint8_t ch = (uint8_t)getstr(tsvalue(key))[0];\n'
        '            if (ch != 0) {\n'
        '              const int dims = G(L)->zlua_vtypes[vid].dims;\n'
        '              int comp = -1;\n'
        '              if (ch == G(L)->zlua_vtypes[vid].fieldChar[0]) comp = 0;\n'
        '              else if (ch == G(L)->zlua_vtypes[vid].fieldChar[1]) comp = 1;\n'
        '              else if (dims == 3 && ch == G(L)->zlua_vtypes[vid].fieldChar[2]) comp = 2;\n'
        '              if (comp >= 0) {\n'
        '                lua_Number nv;\n'
        '                if (!tonumber(val, &nv))\n'
        '                  luaG_runerror(L, "zlua: expected number for struct float field");\n'
        '                TValue *mut = (TValue *)t;\n'
        '                if (comp == 0) mut->value_.v2.x = (float)nv;\n'
        '                else if (comp == 1) mut->value_.v2.y = (float)nv;\n'
        '                else mut->z_ = (float)nv;\n'
        '                return;\n'
        '              }\n'
        '            }\n'
        '          }',
        '          if (mt != NULL && zlua_ic_dispatchable(mt)) {\n'
        '            const int dims = G(L)->zlua_vtypes[vid].dims;\n'
        '            int comp = -1;\n'
        '            if (ttisshrstring(key) && tsvalue(key)->shrlen == 1) {\n'
        '              const uint8_t ch = (uint8_t)getstr(tsvalue(key))[0];\n'
        '              if (ch != 0) {\n'
        '                if (ch == G(L)->zlua_vtypes[vid].fieldChar[0]) comp = 0;\n'
        '                else if (ch == G(L)->zlua_vtypes[vid].fieldChar[1]) comp = 1;\n'
        '                else if (dims == 3 && ch == G(L)->zlua_vtypes[vid].fieldChar[2]) comp = 2;\n'
        '              }\n'
        '            }\n'
        '            else if (ttisnumber(key)) {\n'
        '              lua_Integer idx;\n'
        '              if (tointeger(key, &idx) && idx >= 0 && idx < dims) comp = (int)idx;\n'
        '            }\n'
        '            if (comp >= 0) {\n'
        '              lua_Number nv;\n'
        '              if (!tonumber(val, &nv))\n'
        '                luaG_runerror(L, "zlua: expected number for struct float field");\n'
        '              TValue *mut = (TValue *)t;\n'
        '              if (comp == 0) mut->value_.v2.x = (float)nv;\n'
        '              else if (comp == 1) mut->value_.v2.y = (float)nv;\n'
        '              else mut->z_ = (float)nv;\n'
        '              return;\n'
        '            }\n'
        '          }',
    )
    vm = replace_once(
        vm,
        'if (ZLUA_VM_LIKELY((G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_ADD) != 0)) {',
        'if (ZLUA_VM_LIKELY(!L->hookmask && (G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_ADD) != 0)) {',
    )
    vm = replace_once(
        vm,
        'if (ZLUA_VM_LIKELY((G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_SUB) != 0)) {',
        'if (ZLUA_VM_LIKELY(!L->hookmask && (G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_SUB) != 0)) {',
    )
    vm = replace_once(
        vm,
        'if (ZLUA_VM_LIKELY((G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_NEG) != 0)) {',
        'if (ZLUA_VM_LIKELY(!L->hookmask && (G(L)->zlua_vtypes[vid].flags & ZLUA_VTYPE_COMP_NEG) != 0)) {',
    )

    # 3. Refresh stale/empty verified userdata field ICs before falling back into
    # C# FieldInfo.GetValue/SetValue (eliminates 32B/field boxing after epoch bumps).
    vm = replace_once(
        vm,
        '          else {\n'
        '            Protect(luaV_finishget(L, upval, rc, ra, slot));\n'
        '            if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '              const TValue *origUp = cl->upvals[GETARG_B(i)]->v;\n'
        '              if (ttisfulluserdata(origUp) ||\n'
        '#if ZLUA_VM_INLINE_VEC\n'
        '                  ttis_zvec(origUp) ||\n'
        '#endif\n'
        '                  (ttistable(origUp) && hvalue(origUp)->metatable != NULL && zlua_ic_dispatchable(hvalue(origUp)->metatable))) {\n'
        '                zlua_ic_populate_access(L, ic, ZLUA_READ, origUp, RKC(i), ISK(GETARG_C(i)));\n'
        '              }\n'
        '            }',
        '          else {\n'
        '            if (!L->hookmask && ttisfulluserdata(upval) && ISK(GETARG_C(i)) &&\n'
        '                uvalue(upval)->metatable != NULL && zlua_ic_dispatchable(uvalue(upval)->metatable) &&\n'
        '                ic->kind != ZLUA_IC_EMPTY && ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '              zlua_ic_populate_access(L, ic, ZLUA_READ, upval, rc, 1);\n'
        '              if (ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_get(L, ic, upval, rc, ra))\n'
        '                goto xz_read;\n'
        '            }\n'
        '            const int origUpTag = rttype(upval);\n'
        '            const void *origUpObj = iscollectable(upval) ? (const void *)gcvalue(upval) : NULL;\n'
        '            Protect(luaV_finishget(L, upval, rc, ra, slot));\n'
        '            if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '              const TValue *origUp = cl->upvals[GETARG_B(i)]->v;\n'
        '              const int sameUp = (rttype(origUp) == origUpTag) &&\n'
        '                  (!iscollectable(origUp) || (const void *)gcvalue(origUp) == origUpObj);\n'
        '              if (sameUp && (ttisfulluserdata(origUp) ||\n'
        '#if ZLUA_VM_INLINE_VEC\n'
        '                  ttis_zvec(origUp) ||\n'
        '#endif\n'
        '                  (ttistable(origUp) && hvalue(origUp)->metatable != NULL && zlua_ic_dispatchable(hvalue(origUp)->metatable)))) {\n'
        '                zlua_ic_populate_access(L, ic, ZLUA_READ, origUp, RKC(i), ISK(GETARG_C(i)));\n'
        '              }\n'
        '            }',
    )
    vm = replace_once(
        vm,
        '          else {\n'
        '            const int icCandidate =',
        '          else {\n'
        '            if (!L->hookmask && ttisfulluserdata(rb) && ISK(GETARG_C(i)) &&\n'
        '                uvalue(rb)->metatable != NULL && zlua_ic_dispatchable(uvalue(rb)->metatable) &&\n'
        '                ic->kind != ZLUA_IC_EMPTY && ic->epoch != curEpoch) {\n'
        '              zlua_ic_populate_access(L, ic, ZLUA_READ, rb, rc, 1);\n'
        '              if (ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_get(L, ic, rb, rc, ra))\n'
        '                goto xz_read;\n'
        '            }\n'
        '            const int icCandidate =',
    )
    # Preserve receiver anchoring whenever A == B on slow-path userdata miss,
    # even if the pre-refresh above updated ic->epoch before try_get missed.
    vm = replace_once(
        vm,
        '            const int needAnchor = icCandidate && (GETARG_A(i) == GETARG_B(i)) && (ic->kind == ZLUA_IC_EMPTY || ic->epoch != curEpoch);',
        '            const int needAnchor = icCandidate && (GETARG_A(i) == GETARG_B(i));',
    )
    vm = replace_once(
        vm,
        '          settableProtected(L, upval, rb, rc);\n'
        '          if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '            zlua_ic_populate_access(L, ic, ZLUA_WRITE, cl->upvals[GETARG_A(i)]->v, RKB(i), ISK(GETARG_B(i)));',
        '          if (!L->hookmask && ttisfulluserdata(upval) && ISK(GETARG_B(i)) &&\n'
        '              uvalue(upval)->metatable != NULL && zlua_ic_dispatchable(uvalue(upval)->metatable) &&\n'
        '              ic->kind != ZLUA_IC_EMPTY && ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '            zlua_ic_populate_access(L, ic, ZLUA_WRITE, upval, rb, 1);\n'
        '            if (ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, upval, rb, rc))\n'
        '              vmbreak;\n'
        '          }\n'
        '          const int origUpTag = rttype(upval);\n'
        '          const void *origUpObj = iscollectable(upval) ? (const void *)gcvalue(upval) : NULL;\n'
        '          settableProtected(L, upval, rb, rc);\n'
        '          if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '            const TValue *origUp = cl->upvals[GETARG_A(i)]->v;\n'
        '            const int sameUp = (rttype(origUp) == origUpTag) &&\n'
        '                (!iscollectable(origUp) || (const void *)gcvalue(origUp) == origUpObj);\n'
        '            if (sameUp)\n'
        '              zlua_ic_populate_access(L, ic, ZLUA_WRITE, origUp, RKB(i), ISK(GETARG_B(i)));',
    )
    vm = replace_once(
        vm,
        '          settableProtected(L, ra, rb, rc);\n'
        '          if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '            zlua_ic_populate_access(L, ic, ZLUA_WRITE, RA(i), RKB(i), ISK(GETARG_B(i)));',
        '          if (!L->hookmask && ttisfulluserdata(ra) && ISK(GETARG_B(i)) &&\n'
        '              uvalue(ra)->metatable != NULL && zlua_ic_dispatchable(uvalue(ra)->metatable) &&\n'
        '              ic->kind != ZLUA_IC_EMPTY && ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '            zlua_ic_populate_access(L, ic, ZLUA_WRITE, ra, rb, 1);\n'
        '            if (ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, ra, rb, rc))\n'
        '              vmbreak;\n'
        '          }\n'
        '          settableProtected(L, ra, rb, rc);\n'
        '          if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch) {\n'
        '            zlua_ic_populate_access(L, ic, ZLUA_WRITE, RA(i), RKB(i), ISK(GETARG_B(i)));',
    )
    vm = replace_once(
        vm,
        '          setivalue(ra, luaV_shiftl(ib, -ic));',
        '          setivalue(ra, luaV_shiftl(ib, intop(-, 0, ic)));',
    )
    # R19: align int64 -> double -> float rounding order with xLua cold path (lua_tonumber -> float).
    vm = replace_once(
        vm,
        '      return ttisfloat(v) ? (float)fltvalue(v) : (float)ivalue(v);',
        '      return ttisfloat(v) ? (float)fltvalue(v) : (float)(double)ivalue(v);',
    )
    vm = replace_once(
        vm,
        '    float fv = ttisfloat(val) ? (float)fltvalue(val) : (float)ivalue(val);',
        '    float fv = ttisfloat(val) ? (float)fltvalue(val) : (float)(double)ivalue(val);',
    )
    # U20: preserve receiver writeback when an inline zvec falls back to generic __newindex
    # (e.g. after metatable mutation revokes ZLUA_WATCH_XLUA fast dispatch).
    vm = replace_once(
        vm,
        '    /* try the metamethod */\n'
        '    if (ttisfunction(tm)) {\n'
        '      luaT_callTM(L, tm, t, key, val, 0);\n'
        '      return;\n'
        '    }',
        '    /* try the metamethod */\n'
        '    if (ttisfunction(tm)) {\n'
        '#if defined(ZLUA_VM) && ZLUA_VM_INLINE_VEC\n'
        '      if (ttis_zvec(t)) {\n'
        '        xzlua_zvec_finishset(L, tm, t, key, val);\n'
        '        return;\n'
        '      }\n'
        '#endif\n'
        '      luaT_callTM(L, tm, t, key, val, 0);\n'
        '      return;\n'
        '    }',
    )
    # #35: OP_NEWTABLE uses luaH_init_sized (zero C++ try/catch, zero empty-hash rehash loop)
    vm = replace_once(
        vm,
        '      vmcase(OP_NEWTABLE) {\n'
        '        int b = GETARG_B(i);\n'
        '        int c = GETARG_C(i);\n'
        '        Table *t = luaH_new(L);\n'
        '        sethvalue(L, ra, t);\n'
        '        if (b != 0 || c != 0)\n'
        '          luaH_resize(L, t, luaO_fb2int(b), luaO_fb2int(c));\n'
        '        checkGC(L, ra + 1);\n'
        '        vmbreak;\n'
        '      }',
        '      vmcase(OP_NEWTABLE) {\n'
        '        int b = GETARG_B(i);\n'
        '        int c = GETARG_C(i);\n'
        '        if (b != 0 || c != 0)\n'
        '          luaH_new_sized(L, ra, luaO_fb2int(b), luaO_fb2int(c));\n'
        '        else {\n'
        '          Table *t = luaH_new(L);\n'
        '          sethvalue(L, ra, t);\n'
        '        }\n'
        '        checkGC(L, ra + 1);\n'
        '        vmbreak;\n'
        '      }',
    )
    # #33/#32: Lua table multi-instance slot hint, Lua OOP metatable OP_SELF/OP_GETTABLE IC,
    # computed-goto xz_read fix, and JIT array element feedback.
    vm = replace_once(
        vm,
        'ZLUA_VM_FORCEINLINE int zlua_ic_try_get (lua_State *L, const ZLuaICSlot *ic,\n'
        '                                         const TValue *tbl, const TValue *key, StkId out) {\n'
        '  const uint8_t kind = ic->kind;\n'
        '  if (kind == ZLUA_IC_LUA_TABLE_SLOT) {\n'
        '    if (ttistable(tbl) && ic->ptrA == hvalue(tbl) && ic->u32A == hvalue(tbl)->zlua_shape_ver) {\n'
        '      const TValue *sv = (const TValue *)ic->ptrB;\n'
        '      if (!ttisnil(sv)) { setobj2s(L, out, sv); return 1; }\n'
        '    }\n'
        '    return 0;\n'
        '  }',
        'static ZLUA_VM_FORCEINLINE void zlua_ic_record_table_hint (\n'
        '    ZLuaICSlot *ic, const Table *h, const TValue *slot, const TString *keyTs, uint32_t curEpoch) {\n'
        '  if (isdummy(h)) return;\n'
        '  const uint32_t cap = (h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH)\n'
        '      ? (uint32_t)(h->lastfree - h->node) : (uint32_t)sizenode(h);\n'
        '  const ptrdiff_t byteOff = (const char *)slot - (const char *)h->node;\n'
        '  if (byteOff >= 0 && (size_t)byteOff < (size_t)cap * sizeof(Node) &&\n'
        '      ((size_t)byteOff % sizeof(Node)) == offsetof(Node, i_val)) {\n'
        '    memset(ic, 0, sizeof(*ic));\n'
        '    ic->kind = ZLUA_IC_LUA_TABLE_HINT;\n'
        '    ic->u32A = (uint32_t)((size_t)byteOff / sizeof(Node));\n'
        '    ic->u32B = (uint32_t)rttype(slot);\n'
        '    ic->ptrE = keyTs;\n'
        '    ic->epoch = curEpoch;\n'
        '  }\n'
        '}\n'
        '\n'
        'static ZLUA_VM_FORCEINLINE int zlua_ic_try_lua_mt_method (\n'
        '    lua_State *L, const ZLuaICSlot *ic, const Table *h, StkId out) {\n'
        '  const Table *mt = h->metatable;\n'
        '  if (ZLUA_VM_LIKELY(mt != NULL && mt == (const Table *)ic->ptrA &&\n'
        '                     mt->zlua_shape_ver == ic->u32B)) {\n'
        '    const Table *idxTbl = (const Table *)ic->ptrC;\n'
        '    if (ZLUA_VM_LIKELY((ic->flags == 0 || mt->metatable == idxTbl) &&\n'
        '                       idxTbl->zlua_shape_ver == ic->u32A)) {\n'
        '      const TValue *sv = (const TValue *)ic->ptrB;\n'
        '      if (ZLUA_VM_LIKELY(!ttisnil(sv))) {\n'
        '        setobj2s(L, out, sv);\n'
        '        return 1;\n'
        '      }\n'
        '    }\n'
        '  }\n'
        '  return 0;\n'
        '}\n'
        '\n'
        'static void zlua_ic_populate_lua_mt_method (\n'
        '    lua_State *L, ZLuaICSlot *ic, Table *h, TString *key, uint32_t curEpoch) {\n'
        '  if (h == NULL || h->metatable == NULL || h->metatable->zlua_mt_kind != 0 ||\n'
        '      (h->metatable->zlua_ic_cached & ZLUA_WATCH_XLUA))\n'
        '    return;\n'
        '  Table *mt = h->metatable;\n'
        '  const TValue *mtIdx = luaH_getshortstr(mt, G(L)->tmname[TM_INDEX]);\n'
        '  if (!ttistable(mtIdx)) return;\n'
        '  Table *idxTbl = hvalue(mtIdx);\n'
        '  const TValue *slot = luaH_getshortstr(idxTbl, key);\n'
        '  if (!ttisnil(slot)) {\n'
        '    memset(ic, 0, sizeof(*ic));\n'
        '    ic->kind = ZLUA_IC_LUA_MT_METHOD;\n'
        '    ic->flags = 0;\n'
        '    ic->ptrA = mt;\n'
        '    ic->ptrB = slot;\n'
        '    ic->ptrC = idxTbl;\n'
        '    ic->ptrE = key;\n'
        '    ic->u32A = idxTbl->zlua_shape_ver;\n'
        '    ic->u32B = mt->zlua_shape_ver;\n'
        '    ic->epoch = curEpoch;\n'
        '    mt->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;\n'
        '    idxTbl->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;\n'
        '    return;\n'
        '  }\n'
        '  if (idxTbl == mt && mt->metatable != NULL && mt->metatable->zlua_mt_kind == 0 &&\n'
        '      !(mt->metatable->zlua_ic_cached & ZLUA_WATCH_XLUA)) {\n'
        '    Table *baseMt = mt->metatable;\n'
        '    const TValue *baseIdx = luaH_getshortstr(baseMt, G(L)->tmname[TM_INDEX]);\n'
        '    if (ttistable(baseIdx) && hvalue(baseIdx) == baseMt) {\n'
        '      const TValue *slot2 = luaH_getshortstr(baseMt, key);\n'
        '      if (!ttisnil(slot2)) {\n'
        '        memset(ic, 0, sizeof(*ic));\n'
        '        ic->kind = ZLUA_IC_LUA_MT_METHOD;\n'
        '        ic->flags = 1;\n'
        '        ic->ptrA = mt;\n'
        '        ic->ptrB = slot2;\n'
        '        ic->ptrC = baseMt;\n'
        '        ic->ptrE = key;\n'
        '        ic->u32A = baseMt->zlua_shape_ver;\n'
        '        ic->u32B = mt->zlua_shape_ver;\n'
        '        ic->epoch = curEpoch;\n'
        '        mt->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;\n'
        '        baseMt->zlua_ic_cached |= ZLUA_WATCH_ADDRESS | ZLUA_WATCH_VERSION;\n'
        '      }\n'
        '    }\n'
        '  }\n'
        '}\n'
        '\n'
        'ZLUA_VM_FORCEINLINE int zlua_ic_try_get (lua_State *L, const ZLuaICSlot *ic,\n'
        '                                         const TValue *tbl, const TValue *key, StkId out) {\n'
        '  const uint8_t kind = ic->kind;\n'
        '  if (kind == ZLUA_IC_LUA_TABLE_SLOT) {\n'
        '    if (ttistable(tbl) && ic->ptrA == hvalue(tbl) && ic->u32A == hvalue(tbl)->zlua_shape_ver) {\n'
        '      const TValue *sv = (const TValue *)ic->ptrB;\n'
        '      if (!ttisnil(sv)) { setobj2s(L, out, sv); return 1; }\n'
        '    }\n'
        '    return 0;\n'
        '  }\n'
        '  if (kind == ZLUA_IC_LUA_TABLE_HINT) {\n'
        '    if (ZLUA_VM_LIKELY(ttistable(tbl))) {\n'
        '      const Table *h = hvalue(tbl);\n'
        '      if (ZLUA_VM_LIKELY(!(h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH))) {\n'
        '        const uint32_t slot = ic->u32A & ((1u << h->lsizenode) - 1u);\n'
        '        const Node *n = &h->node[slot];\n'
        '        if (ZLUA_VM_LIKELY(ttisshrstring(gkey(n)) && tsvalue(gkey(n)) == (const TString *)ic->ptrE)) {\n'
        '          const TValue *sv = gval(n);\n'
        '          if (ZLUA_VM_LIKELY(!ttisnil(sv))) { setobj2s(L, out, sv); return 1; }\n'
        '        }\n'
        '        return 0;\n'
        '      }\n'
        '      const uint32_t idx = ic->u32A;\n'
        '      const uint32_t cap = (uint32_t)(h->lastfree - h->node);\n'
        '      if (ZLUA_VM_LIKELY(idx < cap)) {\n'
        '        const Node *n = &h->node[idx];\n'
        '        if (ZLUA_VM_LIKELY(ttisshrstring(gkey(n)) && tsvalue(gkey(n)) == (const TString *)ic->ptrE)) {\n'
        '          const TValue *sv = gval(n);\n'
        '          if (ZLUA_VM_LIKELY(!ttisnil(sv))) { setobj2s(L, out, sv); return 1; }\n'
        '        }\n'
        '      }\n'
        '    }\n'
        '    return 0;\n'
        '  }\n'
        '  if (kind == ZLUA_IC_LUA_MT_METHOD) {\n'
        '    if (ZLUA_VM_LIKELY(ttistable(tbl))) {\n'
        '      const Table *h = hvalue(tbl);\n'
        '      const TValue *own = luaH_getshortstr((Table *)h, (TString *)ic->ptrE);\n'
        '      if (ZLUA_VM_UNLIKELY(!ttisnil(own))) { setobj2s(L, out, own); return 1; }\n'
        '      return zlua_ic_try_lua_mt_method(L, ic, h, out);\n'
        '    }\n'
        '    return 0;\n'
        '  }',
    )
    # Under computed-goto, keep OP_GETTABLE hit on its own per-opcode vmbreak BTB slot.
    vm = replace_once(
        vm,
        '      xz_read:\n'
        '        vmfetch();\n'
        '        if (GET_OPCODE(i) == OP_ADD) goto xz_add;\n'
        '        if (GET_OPCODE(i) != OP_GETTABLE) goto xz_dispatch;',
        '      xz_read:\n'
        '#if defined(ZLUA_USE_COMPUTED_GOTO) && ZLUA_USE_COMPUTED_GOTO\n'
        '        vmbreak;\n'
        '#else\n'
        '        vmfetch();\n'
        '        if (GET_OPCODE(i) == OP_ADD) goto xz_add;\n'
        '        if (GET_OPCODE(i) != OP_GETTABLE) goto xz_dispatch;\n'
        '#endif',
    )
    # Record 1-time Lua dense array element type & sparsity feedback for E2 JIT (zero E1 cost).
    vm = replace_once(
        vm,
        '            if (ZLUA_VM_LIKELY((lua_Unsigned)idx - 1u < (lua_Unsigned)h->sizearray)) {\n'
        '              const TValue *slot = &h->array[idx - 1];\n'
        '              if (ZLUA_VM_LIKELY(!ttisnil(slot))) {\n'
        '                setobj2s(L, ra, slot);\n'
        '                vmbreak;\n'
        '              }\n'
        '              if (ZLUA_VM_LIKELY(h->metatable == NULL)) {\n'
        '                setnilvalue(ra);\n'
        '                vmbreak;\n'
        '              }\n'
        '            }',
        '            if (ZLUA_VM_LIKELY((lua_Unsigned)idx - 1u < (lua_Unsigned)h->sizearray)) {\n'
        '              const TValue *slot = &h->array[idx - 1];\n'
        '              if (ZLUA_VM_LIKELY(!ttisnil(slot))) {\n'
        '#if ZLUA_VM_NATIVE_JIT\n'
        '                if (ZLUA_VM_UNLIKELY(icTable != NULL)) {\n'
        '                  ZLuaICSlot *aic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);\n'
        '                  const uint32_t ep = G(L)->zlua_ic_epoch;\n'
        '                  if (ZLUA_VM_UNLIKELY(aic->kind == ZLUA_IC_EMPTY || aic->epoch != ep)) {\n'
        '                    memset(aic, 0, sizeof(*aic));\n'
        '                    aic->kind = ZLUA_IC_LUA_ARR_FEEDBACK;\n'
        '                    aic->u32B = (uint32_t)rttype(slot);\n'
        '                    aic->epoch = ep;\n'
        '                  } else if (ZLUA_VM_UNLIKELY(aic->kind == ZLUA_IC_LUA_ARR_FEEDBACK)) {\n'
        '                    if (aic->u32B == LUA_TNIL) aic->u32B = (uint32_t)rttype(slot);\n'
        '                    else if (aic->u32B != (uint32_t)rttype(slot)) aic->flags |= 2u;\n'
        '                  }\n'
        '                }\n'
        '#endif\n'
        '                setobj2s(L, ra, slot);\n'
        '                vmbreak;\n'
        '              }\n'
        '              if (ZLUA_VM_LIKELY(h->metatable == NULL)) {\n'
        '#if ZLUA_VM_NATIVE_JIT\n'
        '                if (ZLUA_VM_UNLIKELY(icTable != NULL)) {\n'
        '                  ZLuaICSlot *aic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);\n'
        '                  const uint32_t ep = G(L)->zlua_ic_epoch;\n'
        '                  if (ZLUA_VM_UNLIKELY(aic->kind == ZLUA_IC_EMPTY || aic->epoch != ep)) {\n'
        '                    memset(aic, 0, sizeof(*aic));\n'
        '                    aic->kind = ZLUA_IC_LUA_ARR_FEEDBACK;\n'
        '                    aic->u32B = LUA_TNIL;\n'
        '                    aic->flags = 1u;\n'
        '                    aic->epoch = ep;\n'
        '                  } else if (aic->kind == ZLUA_IC_LUA_ARR_FEEDBACK) {\n'
        '                    aic->flags |= 1u;\n'
        '                  }\n'
        '                }\n'
        '#endif\n'
        '                setnilvalue(ra);\n'
        '                vmbreak;\n'
        '              }\n'
        '            }',
    )
    # OP_GETTABLE: upgrade ZLUA_IC_LUA_TABLE_SLOT -> ZLUA_IC_LUA_TABLE_HINT on multi-instance tables,
    # record key/type hint, and populate ZLUA_IC_LUA_MT_METHOD on Lua table metatable miss.
    vm = replace_once(
        vm,
        '            if ((ic->kind == ZLUA_IC_EMPTY || ic->epoch != curEpoch ||\n'
        '                 (ic->kind == ZLUA_IC_LUA_TABLE_SLOT && ic->ptrA == h && ic->u32A != h->zlua_shape_ver)) &&\n'
        '                ISK(GETARG_C(i)) && ttisshrstring(rc) && h != NULL && h->zlua_mt_kind == 0) {\n'
        '              memset(ic, 0, sizeof(*ic));\n'
        '              ic->kind = ZLUA_IC_LUA_TABLE_SLOT;\n'
        '              ic->ptrA = h;\n'
        '              ic->ptrB = slot;\n'
        '              ic->u32A = h->zlua_shape_ver;\n'
        '              ic->epoch = curEpoch;\n'
        '              h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;\n'
        '            }',
        '            if (ISK(GETARG_C(i)) && ttisshrstring(rc) && h != NULL && h->zlua_mt_kind == 0) {\n'
        '              if (ic->kind == ZLUA_IC_EMPTY || ic->epoch != curEpoch ||\n'
        '                  (ic->kind == ZLUA_IC_LUA_TABLE_SLOT && ic->ptrA == h && ic->u32A != h->zlua_shape_ver)) {\n'
        '                memset(ic, 0, sizeof(*ic));\n'
        '                ic->kind = ZLUA_IC_LUA_TABLE_SLOT;\n'
        '                ic->ptrA = h;\n'
        '                ic->ptrB = slot;\n'
        '                ic->ptrE = tsvalue(rc);\n'
        '                ic->u32A = h->zlua_shape_ver;\n'
        '                ic->u32B = (uint32_t)rttype(slot);\n'
        '                ic->epoch = curEpoch;\n'
        '                h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;\n'
        '              } else if ((ic->kind == ZLUA_IC_LUA_TABLE_SLOT && ic->ptrA != h) ||\n'
        '                         ic->kind == ZLUA_IC_LUA_TABLE_HINT) {\n'
        '                zlua_ic_record_table_hint(ic, h, slot, tsvalue(rc), curEpoch);\n'
        '              }\n'
        '            }',
    )
    vm = replace_once(
        vm,
        '            const int icCandidate =\n'
        '                ttisfulluserdata(rb) ||\n'
        '#if ZLUA_VM_INLINE_VEC\n'
        '                ttis_zvec(rb) ||\n'
        '#endif\n'
        '                (ttistable(rb) && hvalue(rb)->metatable != NULL && zlua_ic_dispatchable(hvalue(rb)->metatable));\n'
        '            const int needAnchor = icCandidate && (GETARG_A(i) == GETARG_B(i));',
        '            const int luaMtCandidate =\n'
        '                ISK(GETARG_C(i)) && ttisshrstring(rc) && ttistable(rb) &&\n'
        '                hvalue(rb)->metatable != NULL && hvalue(rb)->metatable->zlua_mt_kind == 0 &&\n'
        '                !(hvalue(rb)->metatable->zlua_ic_cached & ZLUA_WATCH_XLUA);\n'
        '            const int icCandidate =\n'
        '                ttisfulluserdata(rb) ||\n'
        '#if ZLUA_VM_INLINE_VEC\n'
        '                ttis_zvec(rb) ||\n'
        '#endif\n'
        '                (ttistable(rb) && hvalue(rb)->metatable != NULL && zlua_ic_dispatchable(hvalue(rb)->metatable));\n'
        '            const int needAnchor = (icCandidate || luaMtCandidate) && (GETARG_A(i) == GETARG_B(i));',
    )
    vm = replace_once(
        vm,
        '            if (icCandidate && (ic->kind == ZLUA_IC_EMPTY || ic->epoch != G(L)->zlua_ic_epoch)) {\n'
        '              const TValue *origTbl = needAnchor ? restorestack(L, anchorOff) : RB(i);\n'
        '              zlua_ic_populate_access(L, ic, ZLUA_READ, origTbl, RKC(i), ISK(GETARG_C(i)));\n'
        '            }',
        '            icTable = cl->p->zlua_ic;\n'
        '            if (icTable != NULL) {\n'
        '              ZLuaICSlot *ic2 = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);\n'
        '              if (icCandidate && (ic2->kind == ZLUA_IC_EMPTY || ic2->epoch != G(L)->zlua_ic_epoch)) {\n'
        '                const TValue *origTbl = needAnchor ? restorestack(L, anchorOff) : RB(i);\n'
        '                zlua_ic_populate_access(L, ic2, ZLUA_READ, origTbl, RKC(i), ISK(GETARG_C(i)));\n'
        '              } else if (luaMtCandidate && (ic2->kind == ZLUA_IC_EMPTY || ic2->epoch != G(L)->zlua_ic_epoch ||\n'
        '                                            ic2->kind == ZLUA_IC_LUA_MT_METHOD)) {\n'
        '                const TValue *origTbl = needAnchor ? restorestack(L, anchorOff) : RB(i);\n'
        '                if (ttistable(origTbl) && ttisshrstring(RKC(i)))\n'
        '                  zlua_ic_populate_lua_mt_method(L, ic2, hvalue(origTbl), tsvalue(RKC(i)), G(L)->zlua_ic_epoch);\n'
        '              }\n'
        '            }',
    )
    # OP_SETTABLE: fast Lua table short-string hint write (accelerates E1 & feeds E2 JIT nodeIdx).
    vm = replace_once(
        vm,
        '          settableProtected(L, ra, rb, rc);\n'
        '          vmbreak;\n'
        '        }\n'
        '        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {\n'
        '          settableProtected(L, ra, rb, rc);\n'
        '          vmbreak;\n'
        '        }\n'
        '        {\n'
        '          ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);\n'
        '          if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, ra, rb, rc))) {',
        '          if (icTable != NULL && !L->hookmask && ISK(GETARG_B(i)) && ttisshrstring(rb) &&\n'
        '              !zlua_table_watches_mutation(h) && h->zlua_mt_kind == 0) {\n'
        '            const size_t pcIdx = (size_t)(ci->u.l.savedpc - codeStart - 1);\n'
        '            ZLuaICSlot *sic = icTable + pcIdx;\n'
        '            const uint32_t ep = G(L)->zlua_ic_epoch;\n'
        '            if (ZLUA_VM_LIKELY(sic->epoch == ep && sic->kind == ZLUA_IC_LUA_TABLE_HINT)) {\n'
        '              const uint32_t cap = (h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH)\n'
        '                  ? (uint32_t)(h->lastfree - h->node) : (uint32_t)sizenode(h);\n'
        '              if (ZLUA_VM_LIKELY(sic->u32A < cap)) {\n'
        '                Node *n = &h->node[sic->u32A];\n'
        '                if (ZLUA_VM_LIKELY(ttisshrstring(gkey(n)) && tsvalue(gkey(n)) == (const TString *)sic->ptrE &&\n'
        '                                   !ttisnil(gval(n)))) {\n'
        '                  setobj2t(L, gval(n), rc);\n'
        '                  luaC_barrierback(L, h, rc);\n'
        '                  vmbreak;\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '            settableProtected(L, ra, rb, rc);\n'
        '            icTable = cl->p->zlua_ic;\n'
        '            if (icTable != NULL) {\n'
        '              ZLuaICSlot *sic2 = icTable + pcIdx;\n'
        '              const uint32_t ep2 = G(L)->zlua_ic_epoch;\n'
        '              if ((sic2->kind == ZLUA_IC_EMPTY || sic2->epoch != ep2 ||\n'
        '                   sic2->kind == ZLUA_IC_LUA_TABLE_HINT) &&\n'
        '                  ttistable(RA(i)) && ttisshrstring(RKB(i))) {\n'
        '                Table *h2 = hvalue(RA(i));\n'
        '                if (!zlua_table_watches_mutation(h2) && h2->zlua_mt_kind == 0) {\n'
        '                  const TValue *s2 = luaH_getshortstr(h2, tsvalue(RKB(i)));\n'
        '                  if (!ttisnil(s2))\n'
        '                    zlua_ic_record_table_hint(sic2, h2, s2, tsvalue(RKB(i)), ep2);\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '            vmbreak;\n'
        '          }\n'
        '          settableProtected(L, ra, rb, rc);\n'
        '          vmbreak;\n'
        '        }\n'
        '        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {\n'
        '          settableProtected(L, ra, rb, rc);\n'
        '          vmbreak;\n'
        '        }\n'
        '        {\n'
        '          ZLuaICSlot *ic = icTable + (size_t)(ci->u.l.savedpc - codeStart - 1);\n'
        '          if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == G(L)->zlua_ic_epoch && zlua_ic_try_set(L, ic, ra, rb, rc))) {',
    )
    # OP_SELF: Lua table OOP metatable method IC (1-hop & 2-hop Class.lua inheritance).
    vm = replace_once(
        vm,
        '        if (ZLUA_VM_LIKELY(ttistable(rb) || icTable == NULL)) {\n'
        '          TString *key = tsvalue(rc);  /* key must be a string */\n'
        '          setobjs2s(L, ra + 1, rb);\n'
        '          if (luaV_fastget(L, rb, key, aux, luaH_getstr)) {\n'
        '            setobj2s(L, ra, aux);\n'
        '          }\n'
        '          else Protect(luaV_finishget(L, rb, rc, ra, aux));\n'
        '          vmbreak;\n'
        '        }',
        '        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {\n'
        '          TString *key = tsvalue(rc);  /* key must be a string */\n'
        '          setobjs2s(L, ra + 1, rb);\n'
        '          if (luaV_fastget(L, rb, key, aux, luaH_getstr)) {\n'
        '            setobj2s(L, ra, aux);\n'
        '          }\n'
        '          else Protect(luaV_finishget(L, rb, rc, ra, aux));\n'
        '          vmbreak;\n'
        '        }\n'
        '        if (ZLUA_VM_LIKELY(ttistable(rb))) {\n'
        '          TString *key = tsvalue(rc);  /* key must be a string */\n'
        '          Table *h = hvalue(rb);\n'
        '          setobjs2s(L, ra + 1, rb);\n'
        '          aux = luaH_getstr(h, key);\n'
        '          if (ZLUA_VM_UNLIKELY(!ttisnil(aux))) {\n'
        '            setobj2s(L, ra, aux);\n'
        '            vmbreak;\n'
        '          }\n'
        '          const size_t pcIdx = (size_t)(ci->u.l.savedpc - codeStart - 1);\n'
        '          ZLuaICSlot *ic = icTable + pcIdx;\n'
        '          const uint32_t curEpoch = G(L)->zlua_ic_epoch;\n'
        '          if (ZLUA_VM_LIKELY(!L->hookmask && ic->epoch == curEpoch && ic->kind == ZLUA_IC_LUA_MT_METHOD &&\n'
        '                             zlua_ic_try_lua_mt_method(L, ic, h, ra))) {\n'
        '            vmbreak;\n'
        '          }\n'
        '          Protect(luaV_finishget(L, rb, rc, ra, aux));\n'
        '          icTable = cl->p->zlua_ic;\n'
        '          if (icTable != NULL && ISK(GETARG_C(i)) && ttisshrstring(RKC(i)) && ttistable(RA(i) + 1)) {\n'
        '            ZLuaICSlot *ic2 = icTable + pcIdx;\n'
        '            if (ic2->kind == ZLUA_IC_EMPTY || ic2->epoch != G(L)->zlua_ic_epoch ||\n'
        '                ic2->kind == ZLUA_IC_LUA_MT_METHOD) {\n'
        '              zlua_ic_populate_lua_mt_method(L, ic2, hvalue(RA(i) + 1), tsvalue(RKC(i)), G(L)->zlua_ic_epoch);\n'
        '            }\n'
        '          }\n'
        '          vmbreak;\n'
        '        }',
    )
    # #32: OP_FORLOOP single-loop failed fast-skip + float loop JIT hook + OP_TFORLOOP ipairs JIT hook.
    vm = replace_once(
        vm,
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT\n'
        '            if (ZLUA_VM_LIKELY(icTable != NULL) && L->hookmask == 0) {\n'
        '              Proto *fp = cl->p;\n'
        '              const int forPc = (int)((ci->u.l.savedpc - GETARG_sBx(i)) - fp->code - 1);\n'
        '              ZLuaICSlot *forIc = &icTable[forPc];\n'
        '              if (ZLUA_VM_UNLIKELY(forIc->kind == ZLUA_IC_FORLOOP_COMPILED ||\n'
        '                                   (forIc->kind == ZLUA_IC_FORLOOP_FAILED &&\n'
        '                                    forIc->epoch != G(L)->zlua_ic_epoch) ||\n'
        '                                   (forIc->kind == ZLUA_IC_EMPTY && !G(L)->zlua_in_jit_loop &&\n'
        '                                    ++forIc->u32A >= ZLUA_JIT_HOT_THRESHOLD))) {\n'
        '                if (zlua_jit_exec_or_compile_loop(L, ci, cl, forPc) != 0) {\n'
        '                  base = ci->u.l.base;\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '#endif\n'
        '          }\n'
        '        }\n'
        '        else {  /* floating loop */\n'
        '          lua_Number step = fltvalue(ra + 2);\n'
        '          lua_Number idx = luai_numadd(L, fltvalue(ra), step); /* inc. index */\n'
        '          lua_Number limit = fltvalue(ra + 1);\n'
        '          if (luai_numlt(0, step) ? luai_numle(idx, limit)\n'
        '                                  : luai_numle(limit, idx)) {\n'
        '            ci->u.l.savedpc += GETARG_sBx(i);  /* jump back */\n'
        '            chgfltvalue(ra, idx);  /* update internal index... */\n'
        '            setfltvalue(ra + 3, idx);  /* ...and external index */\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '            zlua_check_loop_ic(L, ci, cl, icTable, base);\n'
        '#endif\n'
        '          }\n'
        '        }',
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT\n'
        '            if (ZLUA_VM_LIKELY(icTable != NULL) && L->hookmask == 0 &&\n'
        '                !((cl->p->zlua_jit_state & ZLUA_JIT_PROTO_SINGLE_FAILED) &&\n'
        '                  cl->p->zlua_jit_loop_pc == -(int32_t)(G(L)->zlua_ic_epoch & 0x7FFFFFFFu))) {\n'
        '              Proto *fp = cl->p;\n'
        '              const int forPc = (int)((ci->u.l.savedpc - GETARG_sBx(i)) - fp->code - 1);\n'
        '              ZLuaICSlot *forIc = &icTable[forPc];\n'
        '              if (ZLUA_VM_UNLIKELY(forIc->kind == ZLUA_IC_FORLOOP_COMPILED ||\n'
        '                                   (forIc->kind == ZLUA_IC_FORLOOP_FAILED && !(forIc->flags & 1u) &&\n'
        '                                    forIc->epoch != G(L)->zlua_ic_epoch) ||\n'
        '                                   (forIc->kind == ZLUA_IC_EMPTY && !G(L)->zlua_in_jit_loop &&\n'
        '                                    ++forIc->u32A >= ZLUA_JIT_HOT_THRESHOLD))) {\n'
        '                if (zlua_jit_exec_or_compile_loop(L, ci, cl, forPc) != 0) {\n'
        '                  base = ci->u.l.base;\n'
        '                  icTable = cl->p->zlua_ic;\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '#endif\n'
        '          }\n'
        '        }\n'
        '        else {  /* floating loop */\n'
        '          lua_Number step = fltvalue(ra + 2);\n'
        '          lua_Number idx = luai_numadd(L, fltvalue(ra), step); /* inc. index */\n'
        '          lua_Number limit = fltvalue(ra + 1);\n'
        '          if (luai_numlt(0, step) ? luai_numle(idx, limit)\n'
        '                                  : luai_numle(limit, idx)) {\n'
        '            ci->u.l.savedpc += GETARG_sBx(i);  /* jump back */\n'
        '            chgfltvalue(ra, idx);  /* update internal index... */\n'
        '            setfltvalue(ra + 3, idx);  /* ...and external index */\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '            zlua_check_loop_ic(L, ci, cl, icTable, base);\n'
        '#endif\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT\n'
        '            if (ZLUA_VM_LIKELY(icTable != NULL) && L->hookmask == 0 &&\n'
        '                !((cl->p->zlua_jit_state & ZLUA_JIT_PROTO_SINGLE_FAILED) &&\n'
        '                  cl->p->zlua_jit_loop_pc == -(int32_t)(G(L)->zlua_ic_epoch & 0x7FFFFFFFu))) {\n'
        '              Proto *fp = cl->p;\n'
        '              const int forPc = (int)((ci->u.l.savedpc - GETARG_sBx(i)) - fp->code - 1);\n'
        '              ZLuaICSlot *forIc = &icTable[forPc];\n'
        '              if (ZLUA_VM_UNLIKELY(forIc->kind == ZLUA_IC_FORLOOP_COMPILED ||\n'
        '                                   (forIc->kind == ZLUA_IC_FORLOOP_FAILED && !(forIc->flags & 1u) &&\n'
        '                                    forIc->epoch != G(L)->zlua_ic_epoch) ||\n'
        '                                   (forIc->kind == ZLUA_IC_EMPTY && !G(L)->zlua_in_jit_loop &&\n'
        '                                    ++forIc->u32A >= ZLUA_JIT_HOT_THRESHOLD))) {\n'
        '                if (zlua_jit_exec_or_compile_loop(L, ci, cl, forPc) != 0) {\n'
        '                  base = ci->u.l.base;\n'
        '                  icTable = cl->p->zlua_ic;\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '#endif\n'
        '          }\n'
        '        }',
    )
    vm = replace_once(
        vm,
        '      vmcase(OP_TFORLOOP) {\n'
        '        l_tforloop:\n'
        '        if (!ttisnil(ra + 1)) {  /* continue loop? */\n'
        '          setobjs2s(L, ra, ra + 1);  /* save control variable */\n'
        '           ci->u.l.savedpc += GETARG_sBx(i);  /* jump back */\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '          zlua_check_loop_ic(L, ci, cl, icTable, base);\n'
        '#endif\n'
        '        }\n'
        '        vmbreak;\n'
        '      }',
        '      vmcase(OP_TFORLOOP) {\n'
        '        l_tforloop:\n'
        '        if (!ttisnil(ra + 1)) {  /* continue loop? */\n'
        '          setobjs2s(L, ra, ra + 1);  /* save control variable */\n'
        '          ci->u.l.savedpc += GETARG_sBx(i);  /* jump back */\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '          zlua_check_loop_ic(L, ci, cl, icTable, base);\n'
        '#endif\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE && ZLUA_VM_NATIVE_JIT\n'
        '          if (ZLUA_VM_LIKELY(icTable != NULL) && L->hookmask == 0 &&\n'
        '              !((cl->p->zlua_jit_state & ZLUA_JIT_PROTO_SINGLE_FAILED) &&\n'
        '                cl->p->zlua_jit_loop_pc == -(int32_t)(G(L)->zlua_ic_epoch & 0x7FFFFFFFu))) {\n'
        '            Proto *fp = cl->p;\n'
        '            const int tforPc = (int)((ci->u.l.savedpc - GETARG_sBx(i)) - fp->code - 1);\n'
        '            ZLuaICSlot *forIc = &icTable[tforPc];\n'
        '            if (ZLUA_VM_UNLIKELY(forIc->kind == ZLUA_IC_FORLOOP_COMPILED ||\n'
        '                                 (forIc->kind == ZLUA_IC_FORLOOP_FAILED && !(forIc->flags & 1u) &&\n'
        '                                  forIc->epoch != G(L)->zlua_ic_epoch) ||\n'
        '                                 (forIc->kind == ZLUA_IC_EMPTY && !G(L)->zlua_in_jit_loop &&\n'
        '                                  ++forIc->u32A >= ZLUA_JIT_HOT_THRESHOLD))) {\n'
        '              if (zlua_jit_exec_or_compile_tforloop(L, ci, cl, tforPc) != 0) {\n'
        '                base = ci->u.l.base;\n'
        '                icTable = cl->p->zlua_ic;\n'
        '              }\n'
        '            }\n'
        '          }\n'
        '#endif\n'
        '        }\n'
        '        vmbreak;\n'
        '      }',
    )
    # #42: Hint vmfetch() hookmask check as unlikely so luaG_traceexec moves out of hot dispatch.
    vm = replace_once(
        vm,
        '  if (L->hookmask & (LUA_MASKLINE | LUA_MASKCOUNT)) \\\n'
        '    Protect(luaG_traceexec(L)); \\',
        '  if (ZLUA_VM_UNLIKELY(L->hookmask & (LUA_MASKLINE | LUA_MASKCOUNT))) \\\n'
        '    Protect(luaG_traceexec(L)); \\',
    )
    # #38 + #41 + #46: Zero-frame fast paths in OP_CALL (built-in lcf fastcalls extracted to
    # ZLUA_VM_NOINLINE helper to eliminate register pressure in luaV_execute) + fixed-arity
    # LUA_TLCL inline frame setup + OP_RETURN single-result inline frame pop.
    vm = replace_once(
        vm,
        'static ZLUA_VM_NOINLINE ZLuaICSlot *zlua_alloc_proto_ic (lua_State *L, Proto *p) {\n',
        'static ZLUA_VM_NOINLINE lu_byte *zlua_alloc_proto_slot_hint (lua_State *L, Proto *p) {\n'
        '  if (p->zlua_slot_hint != NULL || p->sizecode <= 0)\n'
        '    return p->zlua_slot_hint;\n'
        '  lu_byte *sh = luaM_newvector(L, p->sizecode, lu_byte);\n'
        '  memset(sh, 0, (size_t)p->sizecode);\n'
        '  p->zlua_slot_hint = sh;\n'
        '  return sh;\n'
        '}\n'
        'static ZLUA_VM_NOINLINE void zlua_record_slot_hint (Proto *p, size_t pc_idx, const Table *h, const TValue *slot) {\n'
        '  lu_byte *sh = p->zlua_slot_hint;\n'
        '  if (sh == NULL || isdummy(h) || (h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH)) return;\n'
        '  const ptrdiff_t bo = (const char *)slot - (const char *)h->node;\n'
        '  const uint32_t ncap = (uint32_t)sizenode(h);\n'
        '  if (bo >= 0 && (size_t)bo < (size_t)ncap * sizeof(Node) && ((size_t)bo % sizeof(Node)) == offsetof(Node, i_val)) {\n'
        '    uint32_t idx = (uint32_t)((size_t)bo / sizeof(Node));\n'
        '    if (idx < 255u) sh[pc_idx] = (lu_byte)(idx + 1u);\n'
        '  }\n'
        '}\n'
        'static ZLUA_VM_NOINLINE int zlua_call_lcf_fast (lua_State *L, CallInfo *ci, StkId ra, int b, int nresults) {\n'
        '  const ZLuaBaseFns *bf = zlua_base_fns();\n'
        '  lua_CFunction cf = fvalue(ra);\n'
        '  if (cf == bf->fn_type && b >= 2) {\n'
        '    int tn = ttnov(ra + 1);\n'
        '    if (ZLUA_VM_LIKELY(tn <= LUA_TTHREAD)) {\n'
        '      if (nresults >= 1) {\n'
        '        TString *ts = luaS_new(L, ttypename(tn));\n'
        '        setsvalue2s(L, ra, ts);\n'
        '        for (int ri = 1; ri < nresults; ++ri) setnilvalue(ra + ri);\n'
        '      }\n'
        '      L->top = ci->top;\n'
        '      return 1;\n'
        '    }\n'
        '  }\n'
        '  else if (cf == bf->fn_rawget && b >= 3 && ttistable(ra + 1)) {\n'
        '    if (nresults >= 1) {\n'
        '      const TValue *rv = luaH_get(hvalue(ra + 1), ra + 2);\n'
        '      setobj2s(L, ra, rv);\n'
        '      for (int ri = 1; ri < nresults; ++ri) setnilvalue(ra + ri);\n'
        '    }\n'
        '    L->top = ci->top;\n'
        '    return 1;\n'
        '  }\n'
        '  else if (cf == bf->fn_pairs && b >= 2 && ttistable(ra + 1) &&\n'
        '           hvalue(ra + 1)->metatable == NULL && nresults == 3) {\n'
        '    setfvalue(ra, bf->fn_next);\n'
        '    setnilvalue(ra + 2);\n'
        '    L->top = ci->top;\n'
        '    return 1;\n'
        '  }\n'
        '  else if (cf == bf->fn_ipairs && b >= 2 && ttistable(ra + 1) &&\n'
        '           hvalue(ra + 1)->metatable == NULL && nresults == 3) {\n'
        '    setfvalue(ra, bf->fn_ipairsaux);\n'
        '    setivalue(ra + 2, 0);\n'
        '    L->top = ci->top;\n'
        '    return 1;\n'
        '  }\n'
        '  else if (cf == bf->fn_getmetatable && b >= 2 && ttistable(ra + 1)) {\n'
        '    if (hvalue(ra + 1)->metatable == NULL) {\n'
        '      if (nresults >= 1) {\n'
        '        setnilvalue(ra);\n'
        '        for (int ri = 1; ri < nresults; ++ri) setnilvalue(ra + ri);\n'
        '      }\n'
        '      L->top = ci->top;\n'
        '      return 1;\n'
        '    }\n'
        '  }\n'
        '  else if (nresults == 1) {\n'
        '    const ZLuaMathFns *mf = zlua_math_fns();\n'
        '    if (cf == mf->fn_floor && b == 2) {\n'
        '      if (ttisinteger(ra + 1)) {\n'
        '        setobjs2s(L, ra, ra + 1);\n'
        '        L->top = ci->top;\n'
        '        return 1;\n'
        '      }\n'
        '      else if (ttisfloat(ra + 1)) {\n'
        '        lua_Number d = l_floor(fltvalue(ra + 1));\n'
        '        lua_Integer iv;\n'
        '        if (lua_numbertointeger(d, &iv)) { setivalue(ra, iv); }\n'
        '        else { setfltvalue(ra, d); }\n'
        '        L->top = ci->top;\n'
        '        return 1;\n'
        '      }\n'
        '    }\n'
        '    else if (cf == mf->fn_abs && b == 2) {\n'
        '      if (ttisinteger(ra + 1)) {\n'
        '        lua_Integer n = ivalue(ra + 1);\n'
        '        setivalue(ra, n < 0 ? intop(-, 0, n) : n);\n'
        '        L->top = ci->top;\n'
        '        return 1;\n'
        '      }\n'
        '      else if (ttisfloat(ra + 1)) {\n'
        '        lua_Number d = fltvalue(ra + 1);\n'
        '        setfltvalue(ra, d < 0 ? -d : d);\n'
        '        L->top = ci->top;\n'
        '        return 1;\n'
        '      }\n'
        '    }\n'
        '    else if (cf == mf->fn_sqrt && b == 2 && ttisnumber(ra + 1)) {\n'
        '      setfltvalue(ra, l_mathop(sqrt)(nvalue(ra + 1)));\n'
        '      L->top = ci->top;\n'
        '      return 1;\n'
        '    }\n'
        '    else if ((cf == mf->fn_min || cf == mf->fn_max) && b == 3) {\n'
        '      if (ttisinteger(ra + 1) && ttisinteger(ra + 2)) {\n'
        '        lua_Integer a1 = ivalue(ra + 1), a2 = ivalue(ra + 2);\n'
        '        setivalue(ra, (cf == mf->fn_min) ? (a2 < a1 ? a2 : a1) : (a1 < a2 ? a2 : a1));\n'
        '        L->top = ci->top;\n'
        '        return 1;\n'
        '      }\n'
        '      else if (ttisfloat(ra + 1) && ttisfloat(ra + 2)) {\n'
        '        lua_Number a1 = fltvalue(ra + 1), a2 = fltvalue(ra + 2);\n'
        '        setfltvalue(ra, (cf == mf->fn_min) ? (a2 < a1 ? a2 : a1) : (a1 < a2 ? a2 : a1));\n'
        '        L->top = ci->top;\n'
        '        return 1;\n'
        '      }\n'
        '    }\n'
        '  }\n'
        '  return 0;\n'
        '}\n'
        'static ZLUA_VM_NOINLINE ZLuaICSlot *zlua_alloc_proto_ic (lua_State *L, Proto *p) {\n',
    )
    # #48-1: Pure-Lua hot functions allocate 1 B/inst zlua_slot_hint at call threshold instead of
    # 64 B/inst zlua_ic; zlua_ic is allocated lazily for loops (zlua_check_loop_ic) or C#/OOP IC sites.
    vm = replace_once(
        vm,
        '    if (ZLUA_VM_UNLIKELY(ep->zlua_ic == NULL && ep->sizecode > 0 && ci->u.l.savedpc == ep->code)) {\n'
        '      if (ep->zlua_ic_calls < ZLUA_IC_HOT_THRESHOLD)\n'
        '        ep->zlua_ic_calls++;\n'
        '      if (ep->zlua_ic_calls >= ZLUA_IC_HOT_THRESHOLD)\n'
        '        zlua_alloc_proto_ic(L, ep);\n'
        '    }',
        '    if (ZLUA_VM_UNLIKELY(ep->zlua_slot_hint == NULL && ep->sizecode > 0 && ci->u.l.savedpc == ep->code)) {\n'
        '      if (ep->zlua_ic_calls < ZLUA_IC_HOT_THRESHOLD)\n'
        '        ep->zlua_ic_calls++;\n'
        '      if (ep->zlua_ic_calls >= ZLUA_IC_HOT_THRESHOLD)\n'
        '        zlua_alloc_proto_slot_hint(L, ep);\n'
        '    }',
    )
    vm = replace_once(
        vm,
        '        {\n'
        '          int pr = luaD_precall(L, ra, nresults);\n'
        '          if (ZLUA_VM_UNLIKELY(pr < 0))\n'
        '            return;  /* fast yield */',
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '        if (ZLUA_VM_LIKELY(L->hookmask == 0)) {\n'
        '          if (ZLUA_VM_LIKELY(ttisLclosure(ra))) {\n'
        '            Proto *np = clLvalue(ra)->p;\n'
        '            if (ZLUA_VM_LIKELY(!np->is_vararg && ci->next != NULL &&\n'
        '                               (L->stack_last - L->top) >= np->maxstacksize)) {\n'
        '              int narg = cast_int(L->top - ra) - 1;\n'
        '              for (; narg < np->numparams; narg++)\n'
        '                setnilvalue(L->top++);\n'
        '              CallInfo *nci = ci->next;\n'
        '              nci->func = ra;\n'
        '              nci->u.l.base = ra + 1;\n'
        '              nci->top = ra + 1 + np->maxstacksize;\n'
        '              nci->u.l.savedpc = np->code;\n'
        '              nci->nresults = (short)nresults;\n'
        '              nci->callstatus = CIST_LUA;\n'
        '              L->top = nci->top;\n'
        '              L->ci = ci = nci;\n'
        '              goto newframe;\n'
        '            }\n'
        '          }\n'
        '          else if (ttislcf(ra) && b != 0 && nresults >= 0) {\n'
        '            if (zlua_call_lcf_fast(L, ci, ra, b, nresults)) {\n'
        '              vmbreak;\n'
        '            }\n'
        '          }\n'
        '        }\n'
        '#endif\n'
        '        {\n'
        '          int pr = luaD_precall(L, ra, nresults);\n'
        '          if (ZLUA_VM_UNLIKELY(pr < 0))\n'
        '            return;  /* fast yield */',
    )
    vm = replace_once(
        vm,
        '      vmcase(OP_RETURN)\n'
        '      xz_return: {\n'
        '        int b = GETARG_B(i);\n'
        '        if (cl->p->sizep > 0) luaF_close(L, base);\n'
        '        b = luaD_poscall(L, ci, ra, (b != 0 ? b - 1 : cast_int(L->top - ra)));',
        '      vmcase(OP_RETURN)\n'
        '      xz_return: {\n'
        '        int b = GETARG_B(i);\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '        if (ZLUA_VM_LIKELY(cl->p->sizep == 0 && L->hookmask == 0 &&\n'
        '                           !(ci->callstatus & CIST_FRESH))) {\n'
        '          if (b == 2 && ci->nresults == 1) {\n'
        '            setobjs2s(L, ci->func, ra);\n'
        '            ci = L->ci = ci->previous;\n'
        '            L->top = ci->top;\n'
        '            goto returnframe;\n'
        '          }\n'
        '          if (b == 1 && ci->nresults == 0) {\n'
        '            ci = L->ci = ci->previous;\n'
        '            L->top = ci->top;\n'
        '            goto returnframe;\n'
        '          }\n'
        '        }\n'
        '#endif\n'
        '        if (cl->p->sizep > 0) luaF_close(L, base);\n'
        '        b = luaD_poscall(L, ci, ra, (b != 0 ? b - 1 : cast_int(L->top - ra)));',
    )
    # #37-1: OP_TFORCALL zero-frame fast path for ipairsaux and luaB_next.
    vm = replace_once(
        vm,
        '      vmcase(OP_TFORCALL) {\n'
        '        StkId cb = ra + 3;  /* call base */\n'
        '        setobjs2s(L, cb+2, ra+2);\n'
        '        setobjs2s(L, cb+1, ra+1);\n'
        '        setobjs2s(L, cb, ra);\n'
        '        L->top = cb + 3;  /* func. + 2 args (state and index) */\n'
        '        Protect(luaD_call(L, cb, GETARG_C(i)));',
        '      vmcase(OP_TFORCALL) {\n'
        '        StkId cb = ra + 3;  /* call base */\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '        if (ZLUA_VM_LIKELY(L->hookmask == 0 && ttislcf(ra) && ttistable(ra + 1))) {\n'
        '          const ZLuaBaseFns *bf = zlua_base_fns();\n'
        '          lua_CFunction cf = fvalue(ra);\n'
        '          int nres = GETARG_C(i);\n'
        '          if (cf == bf->fn_ipairsaux && hvalue(ra + 1)->metatable == NULL &&\n'
        '              ttisinteger(ra + 2) && nres >= 1 && nres <= 2) {\n'
        '            Table *h = hvalue(ra + 1);\n'
        '            lua_Integer nextIdx = intop(+, ivalue(ra + 2), 1);\n'
        '            if (ZLUA_VM_LIKELY((lua_Unsigned)nextIdx - 1u < (lua_Unsigned)h->sizearray)) {\n'
        '              const TValue *v = &h->array[nextIdx - 1];\n'
        '              if (ZLUA_VM_LIKELY(!ttisnil(v))) {\n'
        '                setivalue(cb, nextIdx);\n'
        '                if (nres == 2) setobj2s(L, cb + 1, v);\n'
        '              }\n'
        '              else {\n'
        '                setnilvalue(cb);\n'
        '                if (nres == 2) setnilvalue(cb + 1);\n'
        '              }\n'
        '              L->top = ci->top;\n'
        '              i = *(ci->u.l.savedpc++);\n'
        '              ra = RA(i);\n'
        '              lua_assert(GET_OPCODE(i) == OP_TFORLOOP);\n'
        '              goto l_tforloop;\n'
        '            }\n'
        '          }\n'
        '          else if (cf == bf->fn_next && nres >= 1 && nres <= 2) {\n'
        '            Table *h = hvalue(ra + 1);\n'
        '            const TValue *ctrl = ra + 2;\n'
        '            uint32_t startIdx = 0xFFFFFFFFu;\n'
        '            const uint32_t asize = (uint32_t)h->sizearray;\n'
        '            const uint32_t nsize = isdummy(h) ? 0u : ((h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH)\n'
        '                ? (uint32_t)(h->lastfree - h->node) : (uint32_t)sizenode(h));\n'
        '            ZLuaICSlot *pic = (icTable != NULL) ? (icTable + (size_t)(ci->u.l.savedpc - codeStart - 1)) : NULL;\n'
        '            const uint32_t ep = G(L)->zlua_ic_epoch;\n'
        '            if (ttisnil(ctrl)) {\n'
        '              startIdx = 0u;\n'
        '            }\n'
        '            else if (pic != NULL && pic->epoch == ep && pic->kind == ZLUA_IC_LUA_TABLE_SLOT &&\n'
        '                     pic->ptrA == h && pic->u32A == h->zlua_shape_ver) {\n'
        '              const uint32_t prev = pic->u32B;\n'
        '              if (prev > 0u && prev <= asize) {\n'
        '                if (ttisinteger(ctrl) && (lua_Unsigned)ivalue(ctrl) == (lua_Unsigned)prev)\n'
        '                  startIdx = prev;\n'
        '              }\n'
        '              else if (prev > asize && (prev - asize) <= nsize) {\n'
        '                const Node *pn = &h->node[prev - 1u - asize];\n'
        '                if (ttisshrstring(ctrl) && ttisshrstring(gkey(pn)) && tsvalue(ctrl) == tsvalue(gkey(pn)))\n'
        '                  startIdx = prev;\n'
        '                else if (ttisinteger(ctrl) && ttisinteger(gkey(pn)) && ivalue(ctrl) == ivalue(gkey(pn)))\n'
        '                  startIdx = prev;\n'
        '              }\n'
        '            }\n'
        '            if (ZLUA_VM_LIKELY(startIdx != 0xFFFFFFFFu)) {\n'
        '              uint32_t idx = startIdx;\n'
        '              int found = 0;\n'
        '              while (idx < asize) {\n'
        '                const TValue *ev = &h->array[idx];\n'
        '                if (!ttisnil(ev)) {\n'
        '                  setivalue(cb, (lua_Integer)(idx + 1u));\n'
        '                  if (nres == 2) setobj2s(L, cb + 1, ev);\n'
        '                  found = 1;\n'
        '                  ++idx;\n'
        '                  break;\n'
        '                }\n'
        '                ++idx;\n'
        '              }\n'
        '              if (!found) {\n'
        '                uint32_t ni = idx - asize;\n'
        '                while (ni < nsize) {\n'
        '                  const Node *nn = &h->node[ni];\n'
        '                  if (!ttisnil(gval(nn))) {\n'
        '                    if (ZLUA_VM_UNLIKELY(!ttisshrstring(gkey(nn)) && !ttisinteger(gkey(nn)) && !ttisfloat(gkey(nn)) && !ttisboolean(gkey(nn)))) { startIdx = 0xFFFFFFFFu; break; }\n'
        '                    setobj2s(L, cb, gkey(nn));\n'
        '                    if (nres == 2) setobj2s(L, cb + 1, gval(nn));\n'
        '                    found = 1;\n'
        '                    idx = asize + ni + 1u;\n'
        '                    break;\n'
        '                  }\n'
        '                  ++ni;\n'
        '                }\n'
        '              }\n'
        '              if (ZLUA_VM_LIKELY(startIdx != 0xFFFFFFFFu)) {\n'
        '                if (found) {\n'
        '                  if (pic != NULL) {\n'
        '                    pic->kind = ZLUA_IC_LUA_TABLE_SLOT;\n'
        '                    pic->ptrA = h;\n'
        '                    pic->u32A = h->zlua_shape_ver;\n'
        '                    pic->u32B = idx;\n'
        '                    pic->epoch = ep;\n'
        '                    h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;\n'
        '                  }\n'
        '                }\n'
        '                else {\n'
        '                  setnilvalue(cb);\n'
        '                  if (nres == 2) setnilvalue(cb + 1);\n'
        '                }\n'
        '                L->top = ci->top;\n'
        '                i = *(ci->u.l.savedpc++);\n'
        '                ra = RA(i);\n'
        '                lua_assert(GET_OPCODE(i) == OP_TFORLOOP);\n'
        '                goto l_tforloop;\n'
        '              }\n'
        '            }\n'
        '            setobjs2s(L, cb, ra + 2);\n'
        '            int more;\n'
        '            Protect(more = luaH_next(L, h, cb));\n'
        '            ra = RA(i);\n'
        '            cb = ra + 3;\n'
        '            if (!more) {\n'
        '              setnilvalue(cb);\n'
        '              if (nres == 2) setnilvalue(cb + 1);\n'
        '            }\n'
        '            L->top = ci->top;\n'
        '            i = *(ci->u.l.savedpc++);\n'
        '            ra = RA(i);\n'
        '            lua_assert(GET_OPCODE(i) == OP_TFORLOOP);\n'
        '            goto l_tforloop;\n'
        '          }\n'
        '        }\n'
        '#endif\n'
        '        setobjs2s(L, cb+2, ra+2);\n'
        '        setobjs2s(L, cb+1, ra+1);\n'
        '        setobjs2s(L, cb, ra);\n'
        '        L->top = cb + 3;  /* func. + 2 args (state and index) */\n'
        '        Protect(luaD_call(L, cb, GETARG_C(i)));',
    )
    # Allocate 1-byte compact slot hint array alongside zlua_ic (1 byte/inst, 0 64B IC churn).
    vm = replace_once(
        vm,
        '  ZLuaICSlot *ic = luaM_newvector(L, p->sizecode, ZLuaICSlot);\n'
        '  memset(ic, 0, sizeof(ZLuaICSlot) * (size_t)p->sizecode);\n'
        '  p->zlua_ic = ic;\n'
        '  return ic;',
        '  ZLuaICSlot *ic = luaM_newvector(L, p->sizecode, ZLuaICSlot);\n'
        '  memset(ic, 0, sizeof(ZLuaICSlot) * (size_t)p->sizecode);\n'
        '  p->zlua_ic = ic;\n'
        '  if (p->zlua_slot_hint == NULL) {\n'
        '    lu_byte *sh = luaM_newvector(L, p->sizecode, lu_byte);\n'
        '    memset(sh, 0, (size_t)p->sizecode);\n'
        '    p->zlua_slot_hint = sh;\n'
        '  }\n'
        '  return ic;',
    )
    # OP_GETTABLE: 1-byte compact slot-hint fast path (Luau-style, 0 64B IC cache-line churn).
    vm = replace_once(
        vm,
        '      vmcase(OP_GETTABLE) {\n'
        '        StkId rb = RB(i);\n'
        '        TValue *rc = RKC(i);\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '        if (ZLUA_VM_LIKELY(ttistable(rb) && !ISK(GETARG_C(i)))) {',
        '      vmcase(OP_GETTABLE) {\n'
        '        StkId rb = RB(i);\n'
        '        TValue *rc = RKC(i);\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '        if (ZLUA_VM_LIKELY(ttistable(rb) && ISK(GETARG_C(i)) && !L->hookmask)) {\n'
        '          lu_byte *sh = cl->p->zlua_slot_hint;\n'
        '          if (ZLUA_VM_LIKELY(sh != NULL)) {\n'
        '            lu_byte hint = sh[(size_t)(ci->u.l.savedpc - codeStart - 1)];\n'
        '            if (ZLUA_VM_LIKELY(hint != 0u)) {\n'
        '              const Table *h = hvalue(rb);\n'
        '              if (ZLUA_VM_LIKELY(h->zlua_mt_kind == 0 && !(h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH) && ttisshrstring(rc))) {\n'
        '                const Node *n = &h->node[((uint32_t)(hint - 1u)) & ((1u << h->lsizenode) - 1u)];\n'
        '                if (ZLUA_VM_LIKELY(ttisshrstring(gkey(n)) && tsvalue(gkey(n)) == tsvalue(rc) && !ttisnil(gval(n)))) {\n'
        '                  setobj2s(L, ra, gval(n));\n'
        '                  vmbreak;\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '            if (ZLUA_VM_UNLIKELY(icTable == NULL && ttisshrstring(rc))) {\n'
        '              Table *h = hvalue(rb);\n'
        '              if (h->zlua_mt_kind == 0 && h->metatable == NULL) {\n'
        '                const TValue *slot = luaH_getshortstr(h, tsvalue(rc));\n'
        '                if (!ttisnil(slot)) {\n'
        '                  setobj2s(L, ra, slot);\n'
        '                  zlua_record_slot_hint(cl->p, (size_t)(ci->u.l.savedpc - codeStart - 1), h, slot);\n'
        '                  vmbreak;\n'
        '                }\n'
        '              }\n'
        '              else {\n'
        '                icTable = zlua_alloc_proto_ic(L, cl->p);\n'
        '                base = ci->u.l.base;\n'
        '                ra = RA(i); rb = RB(i); rc = RKC(i);\n'
        '              }\n'
        '            }\n'
        '          }\n'
        '        }\n'
        '        else if (ZLUA_VM_UNLIKELY(icTable == NULL && ttisfulluserdata(rb) && cl->p->zlua_slot_hint != NULL)) {\n'
        '          icTable = zlua_alloc_proto_ic(L, cl->p);\n'
        '          base = ci->u.l.base;\n'
        '          ra = RA(i); rb = RB(i); rc = RKC(i);\n'
        '        }\n'
        '        if (ZLUA_VM_LIKELY(ttistable(rb) && !ISK(GETARG_C(i)))) {',
    )
    vm = replace_once(
        vm,
        '                ic->epoch = curEpoch;\n'
        '                h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;\n'
        '              } else if ((ic->kind == ZLUA_IC_LUA_TABLE_SLOT && ic->ptrA != h) ||\n'
        '                         ic->kind == ZLUA_IC_LUA_TABLE_HINT) {\n'
        '                zlua_ic_record_table_hint(ic, h, slot, tsvalue(rc), curEpoch);\n'
        '              }\n'
        '            }',
        '                ic->epoch = curEpoch;\n'
        '                h->zlua_ic_cached |= ZLUA_WATCH_ADDRESS;\n'
        '              } else if ((ic->kind == ZLUA_IC_LUA_TABLE_SLOT && ic->ptrA != h) ||\n'
        '                         ic->kind == ZLUA_IC_LUA_TABLE_HINT) {\n'
        '                zlua_ic_record_table_hint(ic, h, slot, tsvalue(rc), curEpoch);\n'
        '              }\n'
        '              zlua_record_slot_hint(cl->p, (size_t)(ci->u.l.savedpc - codeStart - 1), h, slot);\n'
        '            }',
    )
    # Luau AOT: 1-byte compact slot-hint fast paths for OP_GETTABUP and OP_SETTABLE
    # (0 extra memory, 0 64B IC churn; OP_SETTABLE strictly requires !ttisnil(gval(n)) for #45).
    vm = replace_once(
        vm,
        '      vmcase(OP_GETTABUP) {\n'
        '        TValue *upval = cl->upvals[GETARG_B(i)]->v;\n'
        '        TValue *rc = RKC(i);\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {',
        '      vmcase(OP_GETTABUP) {\n'
        '        TValue *upval = cl->upvals[GETARG_B(i)]->v;\n'
        '        TValue *rc = RKC(i);\n'
        '#if defined(ZLUA_VM) && ZLUA_FAST_METATABLE\n'
        '        if (ZLUA_VM_LIKELY(ttistable(upval) && ISK(GETARG_C(i)) && !L->hookmask)) {\n'
        '          lu_byte *sh = cl->p->zlua_slot_hint;\n'
        '          if (ZLUA_VM_LIKELY(sh != NULL)) {\n'
        '            lu_byte hint = sh[(size_t)(ci->u.l.savedpc - codeStart - 1)];\n'
        '            if (ZLUA_VM_LIKELY(hint != 0u)) {\n'
        '              const Table *h = hvalue(upval);\n'
        '              if (ZLUA_VM_LIKELY(h->zlua_mt_kind == 0 && !(h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH) && ttisshrstring(rc))) {\n'
        '                const Node *n = &h->node[((uint32_t)(hint - 1u)) & ((1u << h->lsizenode) - 1u)];\n'
        '                if (ZLUA_VM_LIKELY(ttisshrstring(gkey(n)) && tsvalue(gkey(n)) == tsvalue(rc) && !ttisnil(gval(n)))) {\n'
        '                  setobj2s(L, ra, gval(n));\n'
        '                  vmbreak;\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '            if (ZLUA_VM_UNLIKELY(icTable == NULL && ttisshrstring(rc))) {\n'
        '              Table *h = hvalue(upval);\n'
        '              if (h->zlua_mt_kind == 0 && h->metatable == NULL) {\n'
        '                const TValue *slot = luaH_getshortstr(h, tsvalue(rc));\n'
        '                if (!ttisnil(slot)) {\n'
        '                  setobj2s(L, ra, slot);\n'
        '                  zlua_record_slot_hint(cl->p, (size_t)(ci->u.l.savedpc - codeStart - 1), h, slot);\n'
        '                  vmbreak;\n'
        '                }\n'
        '              }\n'
        '            }\n'
        '          }\n'
        '        }\n'
        '        if (ZLUA_VM_UNLIKELY(icTable == NULL)) {',
    )
    vm = replace_once(
        vm,
        '        if (ZLUA_VM_LIKELY(ttistable(ra))) {\n'
        '          Table *h = hvalue(ra);\n'
        '          if (ZLUA_VM_LIKELY(ttisinteger(rb) && !zlua_table_watches_mutation(h))) {',
        '        if (ZLUA_VM_LIKELY(ttistable(ra))) {\n'
        '          Table *h = hvalue(ra);\n'
        '          if (ZLUA_VM_LIKELY(ISK(GETARG_B(i)) && ttisshrstring(rb) && !L->hookmask && !zlua_table_watches_mutation(h))) {\n'
        '            lu_byte *sh = cl->p->zlua_slot_hint;\n'
        '            if (ZLUA_VM_LIKELY(sh != NULL && !(h->zlua_ic_cached & ZLUA_WATCH_COMPACT_HASH))) {\n'
        '              lu_byte hint = sh[(size_t)(ci->u.l.savedpc - codeStart - 1)];\n'
        '              if (ZLUA_VM_LIKELY(hint != 0u)) {\n'
        '                Node *n = &h->node[((uint32_t)(hint - 1u)) & ((1u << h->lsizenode) - 1u)];\n'
        '                if (ZLUA_VM_LIKELY(ttisshrstring(gkey(n)) && tsvalue(gkey(n)) == tsvalue(rb) && !ttisnil(gval(n)))) {\n'
        '                  setobj2t(L, gval(n), rc);\n'
        '                  luaC_barrierback(L, h, rc);\n'
        '                  vmbreak;\n'
        '                }\n'
        '              }\n'
        '              const TValue *slot = luaH_getshortstr(h, tsvalue(rb));\n'
        '              if (!ttisnil(slot)) {\n'
        '                setobj2t(L, (TValue *)slot, rc);\n'
        '                luaC_barrierback(L, h, rc);\n'
        '                zlua_record_slot_hint(cl->p, (size_t)(ci->u.l.savedpc - codeStart - 1), h, slot);\n'
        '                vmbreak;\n'
        '              }\n'
        '            }\n'
        '          }\n'
        '          if (ZLUA_VM_LIKELY(ttisinteger(rb) && !zlua_table_watches_mutation(h))) {',
    )
    return vm


def zluavm_jit(src):
    """Stage zlua_jit.cpp with int64 -> double -> float rounding parity for JOP_MAKE_ZVEC3_IMM (R19)."""
    old = 'auto immFloat = [](const RegAbs &ra) { return ra.kind == RS_IMM_F64 ? (float)ra.immF64 : (float)ra.immI64; };'
    new = 'auto immFloat = [](const RegAbs &ra) { return ra.kind == RS_IMM_F64 ? (float)ra.immF64 : (float)(double)ra.immI64; };'
    if src.count(old) != 1:
        raise ValueError('unexpected zlua_jit.cpp immFloat lambda')
    src = src.replace(old, new)
    src = src.replace('#include "../', '#include "')
    src = src.replace('#include "zlua_jit.h"', '#include "jit/zlua_jit.h"')
    src = src.replace('#include "zlua_jit_ir.h"', '#include "jit/zlua_jit_ir.h"')
    return src


def zluavm_gc(gc):
    """Ensure ZLuaVM GC marks XZLua watched table slots and notifies xzlua_udata_free before Udata pool reuse."""
    hdr = '#include "lvm.h"'
    if gc.count(hdr) != 1:
        raise ValueError('unexpected ZLuaVM lgc.cpp header')
    gc = gc.replace(hdr, hdr + '\n\nextern "C" void xzlua_udata_free(global_State *g, void *u);')
    old = (
        '#if ZLUA_FAST_METATABLE && !defined(ZLUA_VM)\n'
        '  if (zlua_ic_dispatchable(h) || (h->zlua_ic_cached & ZLUA_WATCH_SOURCE)) {\n'
        '    ZLuaMtCache *mc = zlua_mt_cache(g, h);\n'
        '    if (mc != NULL) {\n'
        '      markvalue(g, &mc->zlua_index);\n'
        '      markvalue(g, &mc->zlua_newindex);\n'
        '    }\n'
        '  }\n'
        '#endif'
    )
    new = (
        '#if ZLUA_FAST_METATABLE\n'
        '  if (h->zlua_ic_cached & (ZLUA_WATCH_XLUA | ZLUA_WATCH_SOURCE)) {\n'
        '    ZLuaMtCache *mc = zlua_mt_cache(g, h);\n'
        '    if (mc != NULL) {\n'
        '      markvalue(g, &mc->zlua_index);\n'
        '      markvalue(g, &mc->zlua_newindex);\n'
        '    }\n'
        '  }\n'
        '#endif'
    )
    if gc.count(old) != 1:
        raise ValueError('unexpected ZLuaVM traversetable guard')
    gc = gc.replace(old, new)
    free_ud = (
        '    case LUA_TUSERDATA: {\n'
        '      Udata *u = gco2u(o);'
    )
    if gc.count(free_ud) != 1:
        raise ValueError('unexpected ZLuaVM freeobj userdata case')
    gc = gc.replace(
        free_ud,
        '    case LUA_TUSERDATA: {\n'
        '      Udata *u = gco2u(o);\n'
        '      xzlua_udata_free(G(L), u);',
    )
    # Link-time guard symbol referenced by layout.cpp so bypassing tools/native.py
    # and compiling frozen lgc.cpp directly fails to link instead of shipping a GC UAF.
    return gc + '\nextern "C" const int xzlua_staged_lgc_guard = 1;\n'


def xlua_inline_vec_clone(src):
    """Allow xlua.structclone(v) and float xlua.genaccessor reads on inline zvec2/zvec3."""
    old = (
        '\tif (!is_cs_data(L, 1) || from->fake_id != -1) {\n'
        '\t\treturn luaL_error(L, "invalid c# struct!");\n'
        '\t}'
    )
    new = (
        '\tif (!is_cs_data(L, 1)) {\n'
        '\t\treturn luaL_error(L, "invalid c# struct!");\n'
        '\t}\n'
        '\tif (from == NULL) {\n'
        '\t\tlua_pushvalue(L, 1);\n'
        '\t\treturn 1;\n'
        '\t}\n'
        '\tif (from->fake_id != -1) {\n'
        '\t\treturn luaL_error(L, "invalid c# struct!");\n'
        '\t}'
    )
    if src.count(old) != 1:
        raise ValueError('unexpected xlua.c css_clone guard')
    src = src.replace(old, new)
    old_float = 'DIRECT_ACCESS(float, lua_pushnumber, lua_tonumber);'
    new_float = (
        'extern int zlua_try_read_zvec_any(lua_State *L, int idx, void **outKlass, float *outFloats, int *outDims);\n'
        'int xlua_struct_get_float(lua_State *L) {\n'
        '\tCSharpStruct *css = (CSharpStruct *)lua_touserdata(L, 1);\n'
        '\tint offset = xlua_tointeger(L, lua_upvalueindex(1));\n'
        '\tfloat val;\n'
        '\tif (css == NULL) {\n'
        '\t\tfloat vals[3];\n'
        '\t\tint dims = 0;\n'
        '\t\tif (offset >= 0 && (offset & 3) == 0 &&\n'
        '\t\t    zlua_try_read_zvec_any(L, 1, NULL, vals, &dims) &&\n'
        '\t\t    (offset >> 2) < dims) {\n'
        '\t\t\tlua_pushnumber(L, vals[offset >> 2]);\n'
        '\t\t\treturn 1;\n'
        '\t\t}\n'
        '\t\treturn luaL_error(L, "invalid c# struct!");\n'
        '\t}\n'
        '\tif (css->fake_id != -1 || css->len < offset + sizeof(float)) {\n'
        '\t\treturn luaL_error(L, "invalid c# struct!");\n'
        '\t} else {\n'
        '\t\tmemcpy(&val, (&(css->data[0]) + offset), sizeof(float));\n'
        '\t\tlua_pushnumber(L, val);\n'
        '\t\treturn 1;\n'
        '\t}\n'
        '}\n'
        'int xlua_struct_set_float(lua_State *L) {\n'
        '\tCSharpStruct *css = (CSharpStruct *)lua_touserdata(L, 1);\n'
        '\tint offset = xlua_tointeger(L, lua_upvalueindex(1));\n'
        '\tfloat val;\n'
        '\tif (css == NULL) {\n'
        '\t\tfloat vals[3];\n'
        '\t\tint dims = 0;\n'
        '\t\tif (zlua_try_read_zvec_any(L, 1, NULL, vals, &dims)) {\n'
        '\t\t\treturn luaL_error(L, "inline vector (XZLUA_INLINE_VECTORS) cannot be mutated via detached genaccessor setter; assign field directly or remove XZLUA_INLINE_VECTORS / build with XZLUA_BOXED_VECTORS");\n'
        '\t\t}\n'
        '\t\treturn luaL_error(L, "invalid c# struct!");\n'
        '\t}\n'
        '\tif (css->fake_id != -1 || css->len < offset + sizeof(float)) {\n'
        '\t\treturn luaL_error(L, "invalid c# struct!");\n'
        '\t} else {\n'
        '\t\tval = (float)lua_tonumber(L, 2);\n'
        '\t\tmemcpy((&(css->data[0]) + offset), &val, sizeof(float));\n'
        '\t\treturn 0;\n'
        '\t}\n'
        '}'
    )
    if src.count(old_float) != 1:
        raise ValueError('unexpected xlua.c float DIRECT_ACCESS')
    return src.replace(old_float, new_float)


def xlua_strict_uint64_parse(src):
    """Stage i64lib.c with strict uint64.parse validation (ERANGE / endptr / sign / NUL) without editing frozen native/xlua/."""
    hdr = '#include <stdlib.h>'
    if src.count(hdr) != 1:
        raise ValueError('unexpected i64lib.c includes')
    src = src.replace(hdr, hdr + '\n#include <errno.h>\n#include <ctype.h>')
    old = (
        'LUALIB_API int uint64_parse(lua_State* L)\n'
        '{\n'
        '    const char* str = lua_tostring(L, 1);\n'
        '    lua_pushuint64(L, strtoull(str, NULL, 0));\n'
        '    return 1;\n'
        '}'
    )
    new = (
        'LUALIB_API int uint64_parse(lua_State* L)\n'
        '{\n'
        '    size_t len = 0;\n'
        '    const char* str = luaL_checklstring(L, 1, &len);\n'
        '    if (strlen(str) != len) {\n'
        '        return luaL_error(L, "invalid uint64 string");\n'
        '    }\n'
        '    const char* p = str;\n'
        '    while (*p && isspace((unsigned char)*p)) ++p;\n'
        '    if (*p == \'-\' || *p == \'\\0\') {\n'
        '        return luaL_error(L, "invalid uint64 string: %s", str);\n'
        '    }\n'
        '    if (*p == \'+\') {\n'
        '        ++p;\n'
        '        if (!isdigit((unsigned char)*p)) {\n'
        '            return luaL_error(L, "invalid uint64 string: %s", str);\n'
        '        }\n'
        '    }\n'
        '    errno = 0;\n'
        '    char* end = NULL;\n'
        '    unsigned long long val = strtoull(p, &end, 0);\n'
        '    if (end == p || errno == ERANGE) {\n'
        '        return luaL_error(L, "invalid uint64 string: %s", str);\n'
        '    }\n'
        '    while (*end && isspace((unsigned char)*end)) ++end;\n'
        '    if (*end != \'\\0\') {\n'
        '        return luaL_error(L, "invalid uint64 string: %s", str);\n'
        '    }\n'
        '    lua_pushuint64(L, (uint64_t)val);\n'
        '    return 1;\n'
        '}'
    )
    old_to_u64 = (
        'LUALIB_API uint64_t lua_touint64(lua_State* L, int pos) {\n'
        '\treturn lua_tointeger(L, pos);\n'
        '}'
    )
    new_to_u64 = (
        'LUALIB_API uint64_t lua_touint64(lua_State* L, int pos) {\n'
        '\tint isnum = 0;\n'
        '\tlua_Integer iv = lua_tointegerx(L, pos, &isnum);\n'
        '\tif (isnum) return (uint64_t)iv;\n'
        '\tif (lua_type(L, pos) == LUA_TNUMBER) {\n'
        '\t\tlua_Number dv = lua_tonumber(L, pos);\n'
        '\t\tif (dv >= 0.0 && dv < 18446744073709551616.0)\n'
        '\t\t\treturn (uint64_t)dv;\n'
        '\t}\n'
        '\treturn 0;\n'
        '}'
    )
    if src.count(old_to_u64) != 1:
        raise ValueError('unexpected i64lib.c lua_touint64')
    src = src.replace(old_to_u64, new_to_u64)
    if src.count(old) != 1:
        raise ValueError('unexpected i64lib.c uint64_parse')
    return src.replace(old, new)


def xlua_bom_loadbuffer(src):
    """Skip a leading UTF-8 BOM (EF BB BF) inside native xluaL_loadbuffer (zero C# copy)."""
    old = (
        'LUALIB_API int xluaL_loadbuffer (lua_State *L, const char *buff, int size,\n'
        '                                const char *name) {\n'
        '\treturn luaL_loadbuffer(L, buff, size, name);\n'
        '}'
    )
    new = (
        'LUALIB_API int xluaL_loadbuffer (lua_State *L, const char *buff, int size,\n'
        '                                const char *name) {\n'
        '\tif (buff != NULL && size >= 3 &&\n'
        '\t    (unsigned char)buff[0] == 0xEF &&\n'
        '\t    (unsigned char)buff[1] == 0xBB &&\n'
        '\t    (unsigned char)buff[2] == 0xBF) {\n'
        '\t\tbuff += 3;\n'
        '\t\tsize -= 3;\n'
        '\t}\n'
        '\treturn luaL_loadbuffer(L, buff, size, name);\n'
        '}'
    )
    if src.count(old) != 1:
        raise ValueError('unexpected xlua.c xluaL_loadbuffer')
    return src.replace(old, new)


def xlua_memory_api(src):
    """Expose xlua.trim_ic, xlua.freeze, xlua.is_frozen, xlua.freeze_batch, xlua.freeze_protos, and xlua.memory_stats in xlualib without editing frozen native/xlua/."""
    old = (
        'static const luaL_Reg xlualib[] = {\n'
        '\t{"sethook", profiler_set_hook},\n'
        '\t{"genaccessor", gen_css_access},\n'
        '\t{"structclone", css_clone},\n'
        '\t{NULL, NULL}\n'
        '};'
    )
    new = (
        'extern int xzlua_trim_ic(lua_State *L);\n'
        'extern int xzlua_freeze(lua_State *L);\n'
        'extern int xzlua_is_frozen(lua_State *L);\n'
        'extern int xzlua_freeze_batch(lua_State *L);\n'
        'extern int xzlua_freeze_protos(lua_State *L);\n'
        'extern int xzlua_memory_stats(lua_State *L);\n'
        'extern int xzlua_jit_stats(lua_State *L);\n'
        'static const luaL_Reg xlualib[] = {\n'
        '\t{"sethook", profiler_set_hook},\n'
        '\t{"genaccessor", gen_css_access},\n'
        '\t{"structclone", css_clone},\n'
        '\t{"trim_ic", xzlua_trim_ic},\n'
        '\t{"freeze", xzlua_freeze},\n'
        '\t{"is_frozen", xzlua_is_frozen},\n'
        '\t{"freeze_batch", xzlua_freeze_batch},\n'
        '\t{"freeze_protos", xzlua_freeze_protos},\n'
        '\t{"memory_stats", xzlua_memory_stats},\n'
        '\t{"jit_stats", xzlua_jit_stats},\n'
        '\t{NULL, NULL}\n'
        '};'
    )
    if src.count(old) != 1:
        raise ValueError('unexpected xlua.c xlualib')
    return src.replace(old, new)


def patch_compat51_lvm(src):
    """Apply Lua 5.1 table __eq semantics under -DXZLUA_COMPAT_5_1 (both tables must share the same __eq)."""
    old = (
        '    case LUA_TTABLE: {\n'
        '      if (hvalue(t1) == hvalue(t2)) return 1;\n'
        '      else if (L == NULL) return 0;\n'
        '      tm = fasttm(L, hvalue(t1)->metatable, TM_EQ);\n'
        '      if (tm == NULL)\n'
        '        tm = fasttm(L, hvalue(t2)->metatable, TM_EQ);\n'
        '      break;  /* will try TM */\n'
        '    }'
    )
    new = (
        '    case LUA_TTABLE: {\n'
        '      if (hvalue(t1) == hvalue(t2)) return 1;\n'
        '      else if (L == NULL) return 0;\n'
        '      tm = fasttm(L, hvalue(t1)->metatable, TM_EQ);\n'
        '#if defined(XZLUA_COMPAT_5_1)\n'
        '      if (tm != NULL) {\n'
        '        const TValue *tm2 = fasttm(L, hvalue(t2)->metatable, TM_EQ);\n'
        '        if (tm2 == NULL || !luaV_rawequalobj(tm, tm2))\n'
        '          return 0;\n'
        '      }\n'
        '#else\n'
        '      if (tm == NULL)\n'
        '        tm = fasttm(L, hvalue(t2)->metatable, TM_EQ);\n'
        '#endif\n'
        '      break;  /* will try TM */\n'
        '    }'
    )
    if src.count(old) != 1:
        raise ValueError('unexpected lvm LUA_TTABLE __eq block')
    return src.replace(old, new)


def patch_compat51_ltablib(src):
    """Apply Lua 5.1 permissive table.insert/table.remove bounds under -DXZLUA_COMPAT_5_1."""
    old_ins = (
        '      luaL_argcheck(L, 1 <= pos && pos <= e, 2, "position out of bounds");\n'
        '      for (i = e; i > pos; i--) {  /* move up elements */\n'
        '        lua_geti(L, 1, i - 1);\n'
        '        lua_seti(L, 1, i);  /* t[i] = t[i - 1] */\n'
        '      }'
    )
    new_ins = (
        '#if defined(XZLUA_COMPAT_5_1)\n'
        '      if (pos >= 1 && pos < e) {\n'
        '        for (i = e; i > pos; i--) {  /* move up elements */\n'
        '          lua_geti(L, 1, i - 1);\n'
        '          lua_seti(L, 1, i);  /* t[i] = t[i - 1] */\n'
        '        }\n'
        '      }\n'
        '#else\n'
        '      luaL_argcheck(L, 1 <= pos && pos <= e, 2, "position out of bounds");\n'
        '      for (i = e; i > pos; i--) {  /* move up elements */\n'
        '        lua_geti(L, 1, i - 1);\n'
        '        lua_seti(L, 1, i);  /* t[i] = t[i - 1] */\n'
        '      }\n'
        '#endif'
    )
    old_rem = (
        '  if (pos != size)  /* validate \'pos\' if given */\n'
        '    luaL_argcheck(L, 1 <= pos && pos <= size + 1, 1, "position out of bounds");'
    )
    new_rem = (
        '#if defined(XZLUA_COMPAT_5_1)\n'
        '  if (pos != size) {\n'
        '    if (pos < 1 || pos > size) {\n'
        '      lua_pushnil(L);\n'
        '      return 1;\n'
        '    }\n'
        '  } else if (size == 0) {\n'
        '    lua_pushnil(L);\n'
        '    return 1;\n'
        '  }\n'
        '#else\n'
        '  if (pos != size)  /* validate \'pos\' if given */\n'
        '    luaL_argcheck(L, 1 <= pos && pos <= size + 1, 1, "position out of bounds");\n'
        '#endif'
    )
    if src.count(old_ins) != 1:
        raise ValueError('unexpected ltablib tinsert bounds')
    if src.count(old_rem) != 1:
        raise ValueError('unexpected ltablib tremove bounds')
    return src.replace(old_ins, new_ins).replace(old_rem, new_rem)


def patch_compat51_lauxlib(src):
    """Allow luaL_checkinteger to truncate finite in-range floats under -DXZLUA_COMPAT_5_1."""
    old = (
        'LUALIB_API lua_Integer luaL_checkinteger (lua_State *L, int arg) {\n'
        '  int isnum;\n'
        '  lua_Integer d = lua_tointegerx(L, arg, &isnum);\n'
        '  if (!isnum) {\n'
        '    interror(L, arg);\n'
        '  }\n'
        '  return d;\n'
        '}'
    )
    new = (
        'LUALIB_API lua_Integer luaL_checkinteger (lua_State *L, int arg) {\n'
        '  int isnum;\n'
        '  lua_Integer d = lua_tointegerx(L, arg, &isnum);\n'
        '  if (!isnum) {\n'
        '#if defined(XZLUA_COMPAT_5_1)\n'
        '    lua_Number num = lua_tonumberx(L, arg, &isnum);\n'
        '    if (isnum && num >= -9223372036854775808.0 && num < 9223372036854775808.0) {\n'
        '      return (lua_Integer)num;\n'
        '    }\n'
        '#endif\n'
        '    interror(L, arg);\n'
        '  }\n'
        '  return d;\n'
        '}'
    )
    if src.count(old) != 1:
        raise ValueError('unexpected lauxlib luaL_checkinteger')
    return src.replace(old, new)


def patch_compat51_linit(src, *, is_cpp=False):
    """Invoke xzlua_compat51_openlibs(L) at the end of luaL_openlibs under -DXZLUA_COMPAT_5_1."""
    decl = (
        'extern "C" void xzlua_compat51_openlibs(lua_State *L);'
        if is_cpp else
        'extern void xzlua_compat51_openlibs(lua_State *L);'
    )
    old = (
        'LUALIB_API void luaL_openlibs (lua_State *L) {\n'
        '  const luaL_Reg *lib;\n'
        '  /* "require" functions from \'loadedlibs\' and set results to global table */\n'
        '  for (lib = loadedlibs; lib->func; lib++) {\n'
        '    luaL_requiref(L, lib->name, lib->func, 1);\n'
        '    lua_pop(L, 1);  /* remove lib */\n'
        '  }\n'
        '}'
    )
    new = (
        '#if defined(XZLUA_COMPAT_5_1)\n'
        f'{decl}\n'
        '#endif\n'
        'LUALIB_API void luaL_openlibs (lua_State *L) {\n'
        '  const luaL_Reg *lib;\n'
        '  /* "require" functions from \'loadedlibs\' and set results to global table */\n'
        '  for (lib = loadedlibs; lib->func; lib++) {\n'
        '    luaL_requiref(L, lib->name, lib->func, 1);\n'
        '    lua_pop(L, 1);  /* remove lib */\n'
        '  }\n'
        '#if defined(XZLUA_COMPAT_5_1)\n'
        '  xzlua_compat51_openlibs(L);\n'
        '#endif\n'
        '}'
    )
    if src.count(old) != 1:
        raise ValueError('unexpected linit luaL_openlibs')
    return src.replace(old, new)


def _collect_sources(out, *, standard, posix, luasocket=True, compat51=False):
    if standard:
        vm, sources = standard_sources(out, compat51=compat51)
        sources.append(NATIVE/'standard.cpp')
    else:
        vm = NATIVE/'zluavm'
        lvm_src = zluavm_dispatch((vm/'lvm.cpp').read_text('utf8'))
        if compat51:
            lvm_src = patch_compat51_lvm(lvm_src)
        staged_lvm = out/'lvm.cpp'
        staged_lvm.write_text(lvm_src, encoding='utf8', newline='\n')
        staged_lgc = out/'lgc.cpp'
        staged_lgc.write_text(zluavm_gc((vm/'lgc.cpp').read_text('utf8')), encoding='utf8', newline='\n')
        staged_lobj = out/'lobject.cpp'
        staged_lobj.write_text(patch_safe_shr_object((vm/'lobject.cpp').read_text('utf8')), encoding='utf8', newline='\n')
        staged_jit = out/'zlua_jit.cpp'
        staged_jit.write_text(zluavm_jit((vm/'jit/zlua_jit.cpp').read_text('utf8')), encoding='utf8', newline='\n')
        staged_map = {'lvm.cpp': staged_lvm, 'lgc.cpp': staged_lgc, 'lobject.cpp': staged_lobj}
        if compat51:
            staged_tab = out/'ltablib.cpp'
            staged_tab.write_text(patch_compat51_ltablib((vm/'ltablib.cpp').read_text('utf8')), encoding='utf8', newline='\n')
            staged_aux = out/'lauxlib.cpp'
            staged_aux.write_text(patch_compat51_lauxlib((vm/'lauxlib.cpp').read_text('utf8')), encoding='utf8', newline='\n')
            staged_init = out/'linit.cpp'
            staged_init.write_text(patch_compat51_linit((vm/'linit.cpp').read_text('utf8'), is_cpp=True), encoding='utf8', newline='\n')
            staged_map.update({'ltablib.cpp': staged_tab, 'lauxlib.cpp': staged_aux, 'linit.cpp': staged_init})
        sources = [staged_map.get(p.name, p) for p in sorted(vm.glob('*.cpp'))]
        sources.extend(staged_jit if p.name == 'zlua_jit.cpp' else p for p in sorted((vm/'jit').glob('*.cpp')))
    xlua = NATIVE/'xlua'
    # The leak checker reads internal VM tables, whose implementation is
    # C++ in ZLuaVM. Only its four public xLua exports need C linkage.
    memory = xlua/'memory_leak_checker.c'
    if not standard:
        leak = memory.read_text('utf-8-sig')
        if leak.count('LUA_API void') != 4:
            raise RuntimeError('unexpected xLua diagnostic exports')
        memory = out/'memory.cpp'
        # On POSIX/ELF/Mach-O, luaconf.h defines LUA_API as `extern`, which GCC rejects
        # inside `extern "C" extern void`. Emit explicit default visibility on POSIX.
        replacement = 'extern "C" __attribute__((visibility("default"))) void' if posix else 'extern "C" LUA_API void'
        memory.write_text(leak.replace('LUA_API void', replacement), encoding='utf8', newline='\n')
    xlua_c = []
    for p in sorted(xlua.rglob('*.c')):
        if p.name == 'memory_leak_checker.c':
            continue
        in_socket = 'luasocket' in p.relative_to(xlua).parts
        if in_socket and not luasocket:
            continue
        if posix and p.name == 'wsocket.c':
            continue
        if p.name == 'xlua.c':
            staged_xlua = out/'xlua.c'
            xlua_src = xlua_memory_api(xlua_bom_loadbuffer(p.read_text('utf-8-sig')))
            if not standard:
                xlua_src = xlua_inline_vec_clone(xlua_src)
            staged_xlua.write_text(xlua_src, encoding='utf8', newline='\n')
            xlua_c.append(staged_xlua)
            continue
        if p.name == 'i64lib.c':
            staged_i64 = out/'i64lib.c'
            staged_i64.write_text(xlua_strict_uint64_parse(p.read_text('utf-8-sig')), encoding='utf8', newline='\n')
            xlua_c.append(staged_i64)
            continue
        xlua_c.append(p)
    if posix and luasocket:
        xlua_c.append(NATIVE/'posix_usocket.c')
    if compat51:
        xlua_c.append(NATIVE/'compat51.c')
    src = [*sources, *xlua_c, memory, NATIVE/'host.cpp', NATIVE/'layout.cpp', NATIVE/'xz_alloc.cpp']
    return vm, xlua, src


def _clang_version(path):
    proc = subprocess.run(
        [str(path), '--version'],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    m = re.search(r'clang version (\d+)\.(\d+)', proc.stdout or '')
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _find_clang_cl():
    """Locate newest modern Windows clang-cl.exe and optional lld-link.exe (for ThinLTO)."""
    env_override = os.environ.get('XZLUA_CLANG_CL')
    if env_override:
        p = Path(env_override)
        if not p.is_file():
            raise FileNotFoundError(f'XZLUA_CLANG_CL does not exist: {p}')
        lld = p.parent / 'lld-link.exe'
        if not lld.is_file():
            w_lld = shutil.which('lld-link')
            lld = Path(w_lld) if w_lld else None
        return p, lld

    cands = []
    vswhere = Path(r'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe')
    if vswhere.is_file():
        proc = subprocess.run(
            [str(vswhere), '-latest', '-products', '*', '-property', 'installationPath'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        vs_root = proc.stdout.strip()
        if vs_root:
            cands.append(Path(vs_root) / 'VC/Tools/Llvm/x64/bin/clang-cl.exe')
    which = shutil.which('clang-cl')
    if which:
        cands.append(Path(which))
    cands.append(Path(r'C:\Program Files\LLVM\bin\clang-cl.exe'))

    found = []
    seen = set()
    for p in cands:
        if p.is_file():
            key = str(p.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            lld = p.parent / 'lld-link.exe'
            if not lld.is_file():
                w_lld = shutil.which('lld-link')
                lld = Path(w_lld) if w_lld else None
            ver = _clang_version(p)
            found.append((ver, lld is not None, p, lld))
    if found:
        found.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return found[0][2], found[0][3]
    raise FileNotFoundError(
        'clang-cl.exe not found in PATH, C:\\Program Files\\LLVM\\bin, or VS LLVM tools. '
        'Install LLVM / Visual Studio C++ Clang tools or set XZLUA_CLANG_CL.'
    )


def _compile_win64_clang_cl(out, jit, *, standard=False, luasocket=True, compat51=False, lto=True):
    setup_compiler()
    clang_cl, lld_link = _find_clang_cl()
    use_thin_lto = bool(lto and lld_link is not None)
    vm, xlua, src = _collect_sources(out, standard=standard, posix=False, luasocket=luasocket, compat51=compat51)
    common = [
        '/nologo', '/utf-8', '/EHsc', '/GR-', '/Gy', '/MD',
        '-Wno-unused-function', '-Wno-deprecated-declarations', '-Wno-unused-command-line-argument',
        '/D_CRT_SECURE_NO_WARNINGS', '/D_WINSOCK_DEPRECATED_NO_WARNINGS',
        '/D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH',
        '/D_DISABLE_CONSTEXPR_MUTEX_CONSTRUCTOR', '/DLUA_COMPAT_APIINTCASTS',
        '/DLUA_LIB', '/DLUA_BUILD_AS_DLL', '/DZLUA_FAST_METATABLE=1',
        '/DZLUA_VM_NATIVE_JIT=' + str(int(jit)),
        '/DZLUA_VM_INLINE_VEC=' + str(int(not standard)),
        *(['/DXLUA_NO_LUASOCKET'] if not luasocket else []),
        *(['/D' + d for d in COMPAT51_DEFS] if compat51 else []),
        *(['/DXZ_STANDARD', '/FI' + str(NATIVE / 'standard_hooks.h'), '/I' + str(out)] if standard else []),
        '/I' + str(NATIVE), '/I' + str(vm), '/I' + str(xlua),
    ]
    if use_thin_lto:
        common.append('-flto=thin')

    jobs = []
    objs = []
    for p in src:
        obj = out / (p.stem + '.obj')
        objs.append(obj)
        opt = ['/clang:-O3', '/Ob2'] if p.name in HOT_NAMES else ['/O1']
        std_flag = ['/std:c++17'] if p.suffix == '.cpp' else []
        cmd = [str(clang_cl), *std_flag, *common, *opt, '/c', str(p), f'/Fo{obj}']
        jobs.append((p.name, cmd))

    (out / 'compile-clang-cl.json').write_text(
        json.dumps([c for _, c in jobs], indent=2) + '\n', encoding='utf8'
    )
    logs = []

    def run_one(item):
        name, cmd = item
        proc = subprocess.run(cmd, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return name, proc.returncode, proc.stdout

    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        for name, rc, text in pool.map(run_one, jobs):
            if text:
                logs.append(f'=== {name} ===\n{text}')
            if rc != 0:
                (out / 'compile.log').write_text('\n'.join(logs), encoding='utf8')
                raise RuntimeError(f'clang-cl compile failed on {name}:\n{text}')

    linker = str(lld_link) if use_thin_lto else 'link.exe'
    link_args = [
        '/nologo', '/DLL', '/Brepro', '/INCREMENTAL:NO', '/OPT:REF', '/OPT:ICF',
        *(['/OPT:LLDLTO=3'] if use_thin_lto else []),
        '/OUT:xlua.dll', *[str(o) for o in objs], *(['ws2_32.lib'] if luasocket else []),
    ]
    (out / 'link.rsp').write_text(
        '\n'.join(subprocess.list2cmdline([str(arg)]) for arg in link_args) + '\n',
        encoding='utf-8-sig', newline='\n',
    )
    proc = subprocess.run([linker, '@link.rsp'], cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if proc.stdout:
        logs.append('=== link ===\n' + proc.stdout)
    (out / 'compile.log').write_text('\n'.join(logs), encoding='utf8')
    if proc.returncode != 0:
        raise RuntimeError(f'clang-cl link failed ({linker}):\n{proc.stdout}')
    return out / 'xlua.dll'


def _compile_win64(out, jit, *, standard=False, luasocket=True, compat51=False, clang_cl=False, lto=True):
    if clang_cl:
        return _compile_win64_clang_cl(out, jit, standard=standard, luasocket=luasocket, compat51=compat51, lto=lto)
    setup_compiler()
    vm, xlua, src = _collect_sources(out, standard=standard, posix=False, luasocket=luasocket, compat51=compat51)
    hot = [p for p in src if p.name in HOT_NAMES]
    cold = [p for p in src if p.name not in HOT_NAMES]
    common = ['/nologo', '/utf-8', '/std:c++17', '/EHsc', '/GR-', '/Gy', '/MD', '/MP5', '/bigobj',
              '/D_CRT_SECURE_NO_WARNINGS', '/D_WINSOCK_DEPRECATED_NO_WARNINGS',
              '/D_DISABLE_CONSTEXPR_MUTEX_CONSTRUCTOR', '/DLUA_COMPAT_APIINTCASTS',
              '/DLUA_LIB', '/DLUA_BUILD_AS_DLL', '/DZLUA_FAST_METATABLE=1',
              '/DZLUA_VM_NATIVE_JIT='+str(int(jit)), '/DZLUA_VM_INLINE_VEC='+str(int(not standard)),
              *(['/DXLUA_NO_LUASOCKET'] if not luasocket else []),
              *(['/D' + d for d in COMPAT51_DEFS] if compat51 else []),
              *(['/DXZ_STANDARD', '/FI'+str(NATIVE/'standard_hooks.h'), '/I'+str(out)] if standard else []),
              '/I'+str(NATIVE), '/I'+str(vm), '/I'+str(xlua)]
    objs = [out/(p.stem+'.obj') for p in src]
    # Long Unity work paths and /MP can exceed the toolchain's command line.
    # Keep replayable response files alongside the captured build log.
    hot_args = [*common, '/O2', '/Ob2', '/Ot', '/GL', '/c', *hot]
    cold_args = [*common, '/O1', '/GL', '/c', *cold]
    link_args = ['/nologo', '/DLL', '/Brepro', '/LTCG', '/INCREMENTAL:NO', '/OPT:REF', '/OPT:ICF',
                 '/OUT:xlua.dll', *objs, *(['ws2_32.lib'] if luasocket else [])]
    for name, items in [('compile.rsp', hot_args), ('compile-cold.rsp', cold_args), ('link.rsp', link_args)]:
        (out/name).write_text('\n'.join(subprocess.list2cmdline([str(arg)]) for arg in items)+'\n',
                              encoding='utf-8-sig', newline='\n')
    with (out/'compile.log').open('wb') as log:
        subprocess.run(['cl.exe', '@compile.rsp'], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True)
        subprocess.run(['cl.exe', '@compile-cold.rsp'], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True)
        subprocess.run(['link.exe', '@link.rsp'], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True)
    return out/'xlua.dll'


def _run_clang_jobs(out, cc, cxx, src, common, *, restricted=False, manifest_name='compile.json', extra_cpp=()):
    jobs = []
    objs = []
    for p in src:
        obj = out/(p.stem+'.o')
        objs.append(obj)
        opt = '-O2' if p.name in HOT_NAMES else '-Os'
        per_file = []
        if restricted and p.name in RESTRICTED_LUA_FILES:
            per_file.extend(['-include', str(NATIVE/'platform_lua_restricted.h')])
        if p.suffix == '.cpp':
            cmd = [cxx, '-std=c++17', '-fexceptions', '-fno-rtti', *extra_cpp, opt, *common, *per_file, '-c', str(p), '-o', str(obj)]
        else:
            cmd = [cc, opt, *common, *per_file, '-c', str(p), '-o', str(obj)]
        jobs.append((p.name, cmd))

    (out/manifest_name).write_text(json.dumps([c for _, c in jobs], indent=2)+'\n', encoding='utf8')
    logs = []

    def run_one(item):
        name, cmd = item
        proc = subprocess.run(cmd, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return name, proc.returncode, proc.stdout

    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        for name, rc, text in pool.map(run_one, jobs):
            if text:
                logs.append(f'=== {name} ===\n{text}')
            if rc != 0:
                (out/'compile.log').write_text('\n'.join(logs), encoding='utf8')
                raise RuntimeError(f'compile failed on {name}:\n{text}')
    return objs, logs


def _compile_android(out, jit, *, arch='arm64', standard=False, ndk=None, luasocket=True, restricted=False, compat51=False):
    _, bin_dir = find_ndk(ndk)
    exe = '.exe' if os.name == 'nt' else ''
    cc = str(bin_dir/('clang'+exe))
    cxx = str(bin_dir/('clang++'+exe))
    triple = 'aarch64-linux-android21' if arch == 'arm64' else 'x86_64-linux-android21'
    target_flag = '--target=' + triple
    vm, xlua, src = _collect_sources(out, standard=standard, posix=True, luasocket=luasocket, compat51=compat51)
    common = [
        target_flag, '-fPIC', '-ffunction-sections', '-fdata-sections',
        '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB',
        *(['-DLUA_USE_IOS'] if restricted else ['-DLUA_USE_POSIX']),
        *(['-DXLUA_NO_LUASOCKET'] if not luasocket else []),
        *(['-D' + d for d in COMPAT51_DEFS] if compat51 else []),
        '-DZLUA_FAST_METATABLE=1',
        '-DZLUA_VM_NATIVE_JIT='+str(int(jit)),
        '-DZLUA_VM_INLINE_VEC='+str(int(not standard)),
        '-I'+str(vm), '-I'+str(xlua), '-I'+str(xlua/'luasocket'), '-I'+str(NATIVE),
    ]
    if standard:
        common.extend(['-DXZ_STANDARD', '-include', str(NATIVE/'standard_hooks.h'), '-I'+str(out)])

    objs, logs = _run_clang_jobs(out, cc, cxx, src, common, restricted=restricted,
                                 manifest_name=f'compile-android-{arch}.json')

    target = out/'libxlua.so'
    link_cmd = [
        cxx, target_flag, '-shared', '-Wl,--gc-sections', '-Wl,--exclude-libs,ALL',
        '-Wl,-z,noexecstack', '-Wl,--build-id=none',
        '-Wl,-z,max-page-size=16384', '-Wl,-z,common-page-size=16384',
        '-static-libstdc++', '-o', str(target), *[str(o) for o in objs], '-lm', '-ldl',
    ]
    proc = subprocess.run(link_cmd, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if proc.stdout:
        logs.append('=== link ===\n' + proc.stdout)
    (out/'compile.log').write_text('\n'.join(logs), encoding='utf8')
    if proc.returncode != 0:
        raise RuntimeError(f'android-{arch} link failed:\n' + proc.stdout)
    strip = bin_dir/('llvm-strip'+exe)
    if strip.is_file():
        subprocess.run([str(strip), '--strip-unneeded', str(target)], cwd=out, check=True)
    if os.name != 'nt':
        os.chmod(target, 0o755)
    binary_gates.verify_android_so(target, arch)
    return target


def _compile_ios_arm64(out, jit, *, standard=False, luasocket=True, compat51=False):
    if jit:
        raise ValueError('iOS forbids runtime JIT (W^X); use standard=True or jit=False')
    if not shutil.which('xcrun'):
        raise RuntimeError('iOS arm64 static build requires macOS Xcode (xcrun)')
    sdk = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
    cc = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '-f', 'clang'], text=True).strip()
    cxx = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '-f', 'clang++'], text=True).strip()
    ar = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '-f', 'ar'], text=True).strip()
    vm, xlua, src = _collect_sources(out, standard=standard, posix=True, luasocket=luasocket, compat51=compat51)
    # Never define LUA_USE_POSIX or LUA_USE_DLOPEN on iOS (App Store rejects popen/system/dlopen).
    common = [
        '-arch', 'arm64', '-isysroot', sdk, '-miphoneos-version-min=12.0',
        '-DXZLUA_STATIC_LIB', '-DLUA_USE_IOS',
        '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB',
        *(['-DXLUA_NO_LUASOCKET'] if not luasocket else []),
        *(['-D' + d for d in COMPAT51_DEFS] if compat51 else []),
        '-DZLUA_FAST_METATABLE=1', '-DZLUA_VM_NATIVE_JIT=0',
        '-DZLUA_VM_INLINE_VEC='+str(int(not standard)),
        '-I'+str(vm), '-I'+str(xlua), '-I'+str(xlua/'luasocket'), '-I'+str(NATIVE),
    ]
    if standard:
        common.extend(['-DXZ_STANDARD', '-include', str(NATIVE/'standard_hooks.h'), '-I'+str(out)])
    objs, logs = _run_clang_jobs(out, cc, cxx, src, common, restricted=True, manifest_name='compile-ios.json')
    (out/'compile.log').write_text('\n'.join(logs), encoding='utf8')
    target = out/'libxlua.a'
    if target.exists():
        target.unlink()
    subprocess.run([ar, 'rcs', str(target), *[str(o) for o in objs]], cwd=out, check=True)
    binary_gates.verify_ios_archive(target)
    return target


def _compile_macos_universal(out, jit, *, standard=False, luasocket=True, bundle_version=None, compat51=False):
    if not shutil.which('xcrun'):
        raise RuntimeError('macOS Universal2 bundle build requires macOS Xcode (xcrun + lipo)')
    sdk = subprocess.check_output(['xcrun', '--sdk', 'macosx', '--show-sdk-path'], text=True).strip()
    cc = subprocess.check_output(['xcrun', '--sdk', 'macosx', '-f', 'clang'], text=True).strip()
    cxx = subprocess.check_output(['xcrun', '--sdk', 'macosx', '-f', 'clang++'], text=True).strip()
    lipo = subprocess.check_output(['xcrun', '--sdk', 'macosx', '-f', 'lipo'], text=True).strip()
    strip = subprocess.check_output(['xcrun', '--sdk', 'macosx', '-f', 'strip'], text=True).strip()
    ver = bundle_version or os.environ.get('XZLUA_VERSION')
    if not ver:
        import funplus_upm as _fupm
        ver = _fupm.VERSION
    slices = []
    for arch, min_ver in (('arm64', '11.0'), ('x86_64', '10.15')):
        sub = out/arch
        sub.mkdir(parents=True, exist_ok=True)
        vm, xlua, src = _collect_sources(sub, standard=standard, posix=True, luasocket=luasocket, compat51=compat51)
        common = [
            '-arch', arch, '-isysroot', sdk, f'-mmacosx-version-min={min_ver}',
            '-fPIC', '-fvisibility=default', '-fvisibility-inlines-hidden',
            '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB', '-DLUA_USE_MACOSX',
            *(['-DXLUA_NO_LUASOCKET'] if not luasocket else []),
            *(['-D' + d for d in COMPAT51_DEFS] if compat51 else []),
            '-DZLUA_FAST_METATABLE=1',
            '-DZLUA_VM_NATIVE_JIT='+str(int(jit)),
            '-DZLUA_VM_INLINE_VEC='+str(int(not standard)),
            '-I'+str(vm), '-I'+str(xlua), '-I'+str(xlua/'luasocket'), '-I'+str(NATIVE),
        ]
        if standard:
            common.extend(['-DXZ_STANDARD', '-include', str(NATIVE/'standard_hooks.h'), '-I'+str(sub)])
        objs, logs = _run_clang_jobs(sub, cc, cxx, src, common, restricted=False,
                                     manifest_name=f'compile-macos-{arch}.json')
        slice_bin = sub/'xlua'
        link_cmd = [
            cxx, '-arch', arch, '-isysroot', sdk, f'-mmacosx-version-min={min_ver}',
            '-bundle', '-Wl,-dead_strip', '-o', str(slice_bin), *[str(o) for o in objs],
        ]
        proc = subprocess.run(link_cmd, cwd=sub, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.stdout:
            logs.append('=== link ===\n' + proc.stdout)
        (sub/'compile.log').write_text('\n'.join(logs), encoding='utf8')
        if proc.returncode != 0:
            raise RuntimeError(f'macos-{arch} link failed:\n' + proc.stdout)
        if strip:
            subprocess.run([strip, '-x', str(slice_bin)], cwd=sub, check=True)
        slices.append(slice_bin)

    bundle = out/'xlua.bundle'
    macos_dir = bundle/'Contents/MacOS'
    macos_dir.mkdir(parents=True, exist_ok=True)
    macho = macos_dir/'xlua'
    subprocess.run([lipo, '-create', *[str(s) for s in slices], '-output', str(macho)], check=True)
    if os.name != 'nt':
        os.chmod(macho, 0o755)
    plist = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        '  <key>CFBundleExecutable</key><string>xlua</string>\n'
        '  <key>CFBundleIdentifier</key><string>com.funplus.xzlua.plugin</string>\n'
        '  <key>CFBundlePackageType</key><string>BNDL</string>\n'
        f'  <key>CFBundleShortVersionString</key><string>{ver}</string>\n'
        f'  <key>CFBundleVersion</key><string>{ver}</string>\n'
        '</dict></plist>\n'
    )
    (bundle/'Contents/Info.plist').write_text(plist, encoding='utf8', newline='\n')
    binary_gates.verify_macos_bundle(bundle, expected_version=ver)
    return bundle


def _compile_ps5(out, jit, *, standard=False, sdk=None, luasocket=False, static_il2cpp=True, prx=False, compat51=False):
    if jit:
        raise ValueError('PS5 forbids runtime JIT (W^X); use standard=True or jit=False')
    _, bin_dir = find_prospero_sdk(sdk)
    exe = '.exe' if os.name == 'nt' else ''
    cc = str(bin_dir/('prospero-clang'+exe))
    cxx = str(bin_dir/('prospero-clang++'+exe))
    ar = str(bin_dir/('prospero-llvm-ar'+exe))
    vm, xlua, src = _collect_sources(out, standard=standard, posix=True, luasocket=luasocket, compat51=compat51)
    # PS5 TRC: never define LUA_USE_POSIX or LUA_USE_DLOPEN, never enable JIT,
    # strip LuaSocket by default, and disable popen/system/tmpnam/tmpfile.
    common = [
        '-fPIC', '-ffunction-sections', '-fdata-sections',
        '-DLUA_COMPAT_APIINTCASTS', '-DLUA_LIB',
        *(['-DXLUA_NO_LUASOCKET'] if not luasocket else []),
        *(['-D' + d for d in COMPAT51_DEFS] if compat51 else []),
        *(['-DXZLUA_PS5_USE_PRX=1'] if prx else ['-DXZLUA_STATIC_LIB']),
        *(['-DXZLUA_STATIC_IL2CPP=1'] if (static_il2cpp and not prx) else []),
        '-DZLUA_FAST_METATABLE=1', '-DZLUA_VM_NATIVE_JIT=0',
        '-DZLUA_VM_INLINE_VEC='+str(int(not standard)),
        '-I'+str(vm), '-I'+str(xlua),
        *(['-I'+str(xlua/'luasocket')] if luasocket else []),
        '-I'+str(NATIVE),
    ]
    if standard:
        common.extend(['-DXZ_STANDARD', '-include', str(NATIVE/'standard_hooks.h'), '-I'+str(out)])
    objs, logs = _run_clang_jobs(out, cc, cxx, src, common, restricted=True, manifest_name='compile-ps5.json')
    if prx:
        target = out/'libxlua.prx'
        proc = subprocess.run([cxx, '-shared', '-Wl,--gc-sections', '-o', str(target), *[str(o) for o in objs]],
                              cwd=out, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.stdout:
            logs.append('=== link ===\n' + proc.stdout)
        (out/'compile.log').write_text('\n'.join(logs), encoding='utf8')
        if proc.returncode != 0:
            raise RuntimeError('ps5 prx link failed:\n' + proc.stdout)
        return target
    (out/'compile.log').write_text('\n'.join(logs), encoding='utf8')
    target = out/'libxlua.a'
    if target.exists():
        target.unlink()
    subprocess.run([ar, 'rcs', str(target), *[str(o) for o in objs]], cwd=out, check=True)
    binary_gates.verify_ps5_archive(target)
    return target


def compile_vm(out, jit, *, standard=False, target='win64', ndk=None, sdk=None,
               luasocket=None, restricted=False, prx=False, bundle_version=None, compat51=False,
               clang_cl=False, lto=True):
    if standard and jit:
        raise ValueError('standard Lua has no JIT')
    if target not in TARGETS:
        raise ValueError(f'unsupported target {target!r}; choose from {TARGETS}')
    if luasocket is None:
        luasocket = target != 'ps5'
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if target == 'win64':
        dll = _compile_win64(out, jit, standard=standard, luasocket=luasocket, compat51=compat51,
                             clang_cl=clang_cl, lto=lto)
        binary_gates.verify_win64_dll(dll)
        return dll
    if target == 'android-arm64':
        return _compile_android(out, jit, arch='arm64', standard=standard, ndk=ndk,
                                luasocket=luasocket, restricted=restricted, compat51=compat51)
    if target == 'android-x86_64':
        return _compile_android(out, jit, arch='x86_64', standard=standard, ndk=ndk,
                                luasocket=luasocket, restricted=restricted, compat51=compat51)
    if target == 'ios-arm64':
        return _compile_ios_arm64(out, jit, standard=standard, luasocket=luasocket, compat51=compat51)
    if target == 'macos-universal':
        return _compile_macos_universal(out, jit, standard=standard, luasocket=luasocket,
                                        bundle_version=bundle_version, compat51=compat51)
    return _compile_ps5(out, jit, standard=standard, sdk=sdk, luasocket=luasocket, prx=prx, compat51=compat51)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--jit', action='store_true')
    parser.add_argument('--standard', action='store_true', help='use the stock Lua 5.3.5 interpreter')
    parser.add_argument('--target', choices=TARGETS, default='win64')
    parser.add_argument('--ndk', type=Path, default=None, help='Android NDK root (for android-arm64/x86_64)')
    parser.add_argument('--sdk', type=Path, default=None, help='Sony Prospero SDK root (for ps5)')
    parser.add_argument('--no-luasocket', action='store_true', help='omit LuaSocket native sources (default on ps5)')
    parser.add_argument('--restricted', action='store_true', help='enforce iOS/PS5 forbidden-API compliance header')
    parser.add_argument('--prx', action='store_true', help='build PS5 PRX dynamic library instead of static libxlua.a')
    parser.add_argument('--compat-51', action='store_true', help='enable optional -DXZLUA_COMPAT_5_1 Lua 5.1 / LuaJIT compat layer')
    parser.add_argument('--clang-cl', action='store_true', help='use Windows Clang-CL (+ lld-link ThinLTO) instead of MSVC cl.exe')
    parser.add_argument('--no-lto', action='store_true', help='disable ThinLTO when compiling with --clang-cl')
    parser.add_argument('--version', default=None, help='optional macOS Info.plist bundle version (defaults to XZLUA_VERSION)')
    args = parser.parse_args()
    ls = False if args.no_luasocket else None
    print(compile_vm(args.out, args.jit, standard=args.standard, target=args.target,
                     ndk=args.ndk, sdk=args.sdk, luasocket=ls, restricted=args.restricted,
                     prx=args.prx, bundle_version=args.version, compat51=args.compat_51,
                     clang_cl=args.clang_cl, lto=not args.no_lto))
