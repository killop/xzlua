"""Exercise the exported VM call boundary without a Unity process (Win64)."""
import argparse
import ctypes as c
from pathlib import Path

from freeze import check


def verify(plugin, jit, standard=False):
    dll = c.CDLL(str(plugin.resolve()))
    ptr, i32 = c.c_void_p, c.c_int32

    def export(name, result, *args):
        fn = getattr(dll, name)
        fn.argtypes = args
        fn.restype = result
        return fn

    check(not (jit and standard), 'standard Lua has no JIT')
    check(export('xzlua_inline_vectors', i32)() == int(not standard), 'wrong host capabilities')
    check(export('xzlua_jit_enabled', i32)() == int(jit), 'wrong VM mode')
    registry = export('xlua_get_registry_index', i32)()
    state = export('luaL_newstate', ptr)()
    check(state, 'cannot open Lua state')

    def api(name, result, *args):
        fn = export(name, result, ptr, *args)
        return lambda *values: fn(state, *values)

    try:
        api('luaL_openlibs', None)()
        top = api('lua_gettop', i32)
        reset = api('lua_settop', None, i32)
        load = api('luaL_loadstring', i32, c.c_char_p)
        call = api('lua_pcallk', i32, i32, i32, i32, c.c_ssize_t, ptr)
        ref = api('luaL_ref', i32, i32)
        intern = api('zlua_fast_intern_shortstr', ptr, c.c_char_p, c.c_size_t, i32, i32)

        def script(source):
            check(top()==0 and load(source)==0 and call(0,1,0,0,None)==0, repr(source))
            return ref(registry)

        script(Path(__file__).with_name('probe_arithmetic.lua').read_bytes())

        def key(text):
            token = intern(text,len(text),0,0)
            check(token and top()==0, 'unbalanced key creation')
            # No matching value on the stack or in the registry at this point.
            api('lua_gc', i32, i32, i32)(2,0)
            return token

        err = script(b'return function(e) return e end')
        table = script(b'return {i32=1,i64=2,f64=3,op=function(self,x,y) return x-y end}')
        for suffix, scalar, value in [('i32', i32, -2147483648), ('i64', c.c_int64, 2**60+9),
                                      ('f64', c.c_double, 1.25)]:
            read = api('zlua_fast_tbl_get_'+suffix+'_ts', i32, i32, ptr, c.POINTER(scalar))
            write = api('zlua_fast_tbl_set_'+suffix+'_ts', i32, i32, ptr, scalar)
            token = key(suffix.encode())
            result = scalar()
            check(write(table,token,value)==1 and read(table,token,c.byref(result))==1 and
                  result.value==value and top()==0, 'scalar round trip '+suffix)
            check(write(table,key(b'absent'),value)==0 and top()==0, 'missing key must use xLua')

        # Probe short-string bucket chains before and after resize, removal
        # and collection. A miss must never reuse a previously resolved slot.
        dense = script(b'dense={};for i=1,512 do dense["k"..i]=i end;return dense')
        lookup = api('zlua_fast_tbl_get_i32_ts', i32, i32, ptr, c.POINTER(i32))
        out = i32()
        for n in range(1,513):
            check(lookup(dense,key(('k'+str(n)).encode()),c.byref(out))==1 and out.value==n,
                  'short key collision')
        script(b'for i=1,512,2 do dense["k"..i]=nil end;'
               b'for i=513,4096 do dense["k"..i]=i end;collectgarbage();return true')
        for n in (1,2,511,512,4096):
            status = lookup(dense,key(('k'+str(n)).encode()),c.byref(out))
            check((status==0 if n%2 else status==1 and out.value==n) and top()==0, 'short key resize')

        pair = api('xzlua_call_pair', i32, i32, i32, i32, i32, c.POINTER(i32))
        member = api('xzlua_call_pair_member', i32, i32, i32, ptr, i32, i32, c.POINTER(i32))
        text = api('xzlua_call_text', i32, i32, i32, ptr, c.POINTER(i32))
        check(member(err,table,key(b'op'),9,4,c.byref(out))==0 and out.value==5, 'receiver')
        check(member(err,table,key(b'missing'),9,4,c.byref(out))==-2 and top()==0, 'member miss')
        # Warm up the same closure through both integer adapters. A hook, or
        # rebinding the reference, must immediately change how the call runs.
        class FastValue(c.Structure):
            _fields_ = [('tag', i32), ('integer', c.c_int64)]
            if not standard:  # the inline vector expands the native union
                _fields_.append(('extra', c.c_int64))

        generic = api('zlua_fast_pcall_prim', i32, i32, i32, i32, c.POINTER(FastValue),
                      i32, c.POINTER(FastValue))
        direct = script(b'function plus(a,b) return a+b end; return plus')
        args = (FastValue * 2)(FastValue(1,2147483647),FastValue(1,1))
        wide = FastValue()
        for _ in range(128):
            check(pair(err,direct,2147483647,1,c.byref(out))==0 and out.value==-2147483648,
                  'typed integer narrowing')
            check(generic(err,direct,2,args,2,c.byref(wide))==0 and wide.integer==2147483648
                  and top()==0, 'full integer result')
        script(b'hooked=0; debug.sethook(function() if debug.getinfo(2,"f").func==plus then '
               b'hooked=hooked+1 end end,"c"); return true')
        check(pair(err,direct,9,4,c.byref(out))==0 and out.value==13, 'traced call')
        script(b'debug.sethook(); assert(hooked==1); debug.getregistry()['+str(direct).encode()+
               b']=function(a,b) return a-b end; return true')
        check(pair(err,direct,9,4,c.byref(out))==0 and out.value==5 and top()==0, 'rebound function')
        length = script(b'return function(s) return #s end')
        check(text(err,length,key(b'unique-key-123'),c.byref(out))==0 and out.value==14, 'text')
        func = script(b'count=0; return function(a,b) count=count+1; '
                      b'if a<0 then error("probe") end; if a==0 then return "7" end; return a+b end')
        check(pair(err,func,2147483647,1,c.byref(out))==0 and out.value==-2147483648, 'narrowing')
        check(pair(err,func,0,0,c.byref(out))==-1 and top()==2, 'completed conversion miss')
        reset(0)
        check(pair(err,func,-1,0,c.byref(out))>0 and top()==2, 'error frame')
        reset(0)
        script(b'assert(count==3); return true')
        notify = api('xzlua_notify', i32, i32, i32, i32)
        receive = script(b'return function(n) count=count+n; if n==2 then error("again") end end')
        check(notify(err,receive,1)==0 and top()==0, 'void call')
        check(notify(err,receive,2)>0 and top()==2, 'void error frame')
        reset(0)
        script(b'assert(count==6); return true')

        # Exercise the real xLua packed header with and without a replaced
        # finalizer. A managed pool callback must never run for these values.
        check(load(b'pool=0; mt={}; return mt,function() pool=pool+1 end')==0 and
              call(0,2,0,0,None)==0, 'create packed metatable')
        api('xzlua_wrap_pool_gc', None)()
        api('lua_setfield', None, i32, c.c_char_p)(-2,b'__gc')
        meta = ref(registry)
        push = api('xlua_pushstruct', ptr, c.c_uint32, i32)
        buffer = api('xzlua_packed_buffer', ptr, i32, i32, c.c_uint32)
        # ObjectTranslator uses lua_pushnumber even for a registry index.
        script(b'mt[1]='+str(meta).encode()+b'.0; return true')
        for size in (4,12,16,128):
            for _ in range(1000):
                check(push(size,meta) and top()==1, 'packed allocation')
                reset(0)
        script(b'collectgarbage(); collectgarbage(); assert(pool==0); return true')
        raw = push(12,meta)
        check(raw and buffer(1,meta,12)==raw and buffer(-1,meta,12)==raw and
              not buffer(1,meta+1,12) and not buffer(1,meta,13) and top()==1,
              'packed return type, size or stack')
        api('lua_setglobal', None, c.c_char_p)(b'value')
        script(b'local alias=value; value=nil; collectgarbage(); assert(getmetatable(alias)==mt); '
               b'debug.setuservalue(alias,{marker=42}); original=mt.__gc; hits=0; '
               b'mt.__gc=function(x) hits=hits+debug.getuservalue(x).marker; original(x) end; '
               b'alias=nil; collectgarbage(); collectgarbage(); assert(hits==42 and pool==0); return true')
        # The same pool closure must still run on ordinary userdata, even
        # when its byte length matches a three-float packed record.
        script(b'mt.__gc=original; return true')
        plain = api('lua_newuserdata',ptr,c.c_size_t)(20)
        c.memset(plain,0,20)
        api('lua_rawgeti',i32,i32,c.c_longlong)(registry,meta)
        check(api('lua_setmetatable',i32,i32)(-2)==1, 'ordinary metatable')
        reset(0)
        script(b'collectgarbage(); collectgarbage(); assert(pool==1 and hits==42); return true')
        check(top()==0, 'stack imbalance')
        print('VM adapter passed', 'standard' if standard else 'JIT' if jit else 'AOT')
    finally:
        api('lua_close', None)()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plugin',type=Path)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--jit', action='store_true')
    mode.add_argument('--standard', action='store_true')
    args=parser.parse_args()
    verify(args.plugin,args.jit,args.standard)
