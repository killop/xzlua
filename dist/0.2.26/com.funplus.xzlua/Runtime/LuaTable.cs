/*
 * Tencent is pleased to support the open source community by making xLua available.
 * Copyright (C) 2016 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License. You may obtain a copy of the License at
 * http://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the specific language governing permissions and limitations under the License.
*/

#if USE_UNI_LUA
using LuaAPI = UniLua.Lua;
using RealStatePtr = UniLua.ILuaState;
using LuaCSFunction = UniLua.CSharpFunctionDelegate;
#else
using LuaAPI = XLua.LuaDLL.Lua;
using RealStatePtr = System.IntPtr;
using LuaCSFunction = XLua.LuaDLL.lua_CSFunction;
#endif

using System;
using System.Collections.Generic;
using System.Text;
using System.Collections;

namespace XLua
{
    public partial class LuaTable : LuaBase
    {
        public LuaTable(int reference, LuaEnv luaenv) : base(reference, luaenv)
        {
        }

        readonly struct TableFrame : IDisposable
        {
            readonly RealStatePtr state;
            internal readonly int Top;
            internal TableFrame(RealStatePtr state)
            {
                this.state = state;
                Top = LuaAPI.lua_gettop(state);
            }
            public void Dispose() => LuaAPI.lua_settop(state, Top);
        }

        void ReadValue<T>(RealStatePtr state, out T value)
        {
            if (LuaAPI.lua_type(state, -1) == LuaTypes.LUA_TNIL &&
                typeof(T).IsValueType() && Nullable.GetUnderlyingType(typeof(T)) == null)
                throw new InvalidCastException("can not assign nil to " + typeof(T).GetFriendlyName());
            luaEnv.translator.Get(state, -1, out value);
        }

        void Lookup<TKey>(RealStatePtr state, TKey key)
        {
            LuaAPI.lua_getref(state, luaReference);
            luaEnv.translator.PushByType(state, key);
#if !USE_UNI_LUA
            // A present value never invokes __index. Keep the original key
            // for a miss so custom serializers and metamethods run once.
            if (LuaAPI.lua_istable(state,-2))
            {
                LuaAPI.lua_pushvalue(state,-1);
                LuaAPI.lua_rawget(state,-3);
                if (!LuaAPI.lua_isnil(state,-1))
                {
                    LuaAPI.lua_remove(state,-2);
                    return;
                }
                LuaAPI.lua_pop(state,1);
            }
#endif
            if (LuaAPI.xlua_pgettable(state, -2) != 0)
                throw new Exception("get field [" + key + "] error:" + LuaAPI.lua_tostring(state, -1));
        }

        // no boxing version get
        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.AggressiveInlining)]
        public void Get<TKey, TValue>(TKey key, out TValue value)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                var L = _L;
                var access = VmTable<TKey,TValue>.Read;
                if (access != null && key is string text &&
                    (VmTable<TKey,TValue>.ExactStringKey || !luaEnv.translator.HasCustomPush(typeof(TKey))) &&
                    TryRead(L,text,access,out value)) return;
                GetFallback(L,key,out value);
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        // no boxing version get
        public bool ContainsKey<TKey>(TKey key)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                var L = _L;
                using (var frame = new TableFrame(L))
                {
                    Lookup(L, key);
                    return LuaAPI.lua_type(L, -1) != LuaTypes.LUA_TNIL;
                }
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        //no boxing version set
        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.AggressiveInlining)]
        public void Set<TKey, TValue>(TKey key, TValue value)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                var L = _L;
                var access = VmTable<TKey,TValue>.Write;
                if (access != null && key is string text &&
                    (VmTable<TKey,TValue>.ExactStringKey || !luaEnv.translator.HasCustomPush(typeof(TKey))))
                {
                    var token = luaEnv.translator.TableKey(L,text);
                    if (token != IntPtr.Zero && access(L,luaReference,token,value)==1) return;
                }
                SetFallback(L,key,value);
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }


        public T GetInPath<T>(string path)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                var L = _L;
                if (path == null) throw new ArgumentNullException(nameof(path));
                using (var frame = new TableFrame(L))
                {
                    LuaAPI.lua_getref(L, luaReference);
                    if (path.IndexOf('\0') >= 0)
                    {
                        string[] parts = path.Split('.');
                        for (int i = 0; i < parts.Length; i++)
                        {
                            LuaAPI.lua_pushstring(L, parts[i]);
                            if (LuaAPI.xlua_pgettable(L, -2) != 0)
                                luaEnv.ThrowExceptionFromError(frame.Top);
                            if (i < parts.Length - 1)
                            {
                                if (LuaAPI.lua_type(L, -1) != LuaTypes.LUA_TTABLE)
                                {
                                    LuaAPI.lua_pushnil(L);
                                    break;
                                }
                                LuaAPI.lua_remove(L, -2);
                            }
                        }
                    }
                    else if (LuaAPI.xlua_pgettable_bypath(L, -1, path) != 0)
                    {
                        luaEnv.ThrowExceptionFromError(frame.Top);
                    }
                    ReadValue(L, out T value);
                    return value;
                }
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        public void SetInPath<T>(string path, T val)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                var L = _L;
                if (path == null) throw new ArgumentNullException(nameof(path));
                using (var frame = new TableFrame(L))
                {
                    LuaAPI.lua_getref(L, luaReference);
                    if (path.IndexOf('\0') >= 0)
                    {
                        string[] parts = path.Split('.');
                        for (int i = 0; i < parts.Length - 1; i++)
                        {
                            LuaAPI.lua_pushstring(L, parts[i]);
                            if (LuaAPI.xlua_pgettable(L, -2) != 0)
                                luaEnv.ThrowExceptionFromError(frame.Top);
                            if (LuaAPI.lua_type(L, -1) != LuaTypes.LUA_TTABLE)
                                throw new LuaException("can not set value to " + path);
                            LuaAPI.lua_remove(L, -2);
                        }
                        LuaAPI.lua_pushstring(L, parts[parts.Length - 1]);
                        luaEnv.translator.PushByType(L, val);
                        if (LuaAPI.xlua_psettable(L, -3) != 0)
                            luaEnv.ThrowExceptionFromError(frame.Top);
                    }
                    else
                    {
                        luaEnv.translator.PushByType(L, val);
                        if (LuaAPI.xlua_psettable_bypath(L, -2, path) != 0)
                            luaEnv.ThrowExceptionFromError(frame.Top);
                    }
                }
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        [Obsolete("use no boxing version: GetInPath/SetInPath Get/Set instead!")]
        public object this[string field]
        {
            get
            {
                return GetInPath<object>(field);
            }
            set
            {
                SetInPath(field, value);
            }
        }

        [Obsolete("use no boxing version: GetInPath/SetInPath Get/Set instead!")]
        public object this[object field]
        {
            get
            {
                return Get<object>(field);
            }
            set
            {
                Set(field, value);
            }
        }

        static bool CanReadKey<T>(ObjectTranslator translator, RealStatePtr L, int keyIdx)
        {
            if (translator.HasCustomCaster(typeof(T)) || translator.Assignable<T>(L, keyIdx))
                return true;
            Type core = Nullable.GetUnderlyingType(typeof(T)) ?? typeof(T);
            return core.IsEnum() && ObjectCasters.CanReadEnumKey(L, keyIdx, core);
        }

        public void ForEach<TKey, TValue>(Action<TKey, TValue> action)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                var L = _L;
                var translator = luaEnv.translator;
                int oldTop = LuaAPI.lua_gettop(L);
                try
                {
                    if (!LuaAPI.lua_checkstack(L, 4))
                        throw new Exception("stack overflow in LuaTable.ForEach");
                    LuaAPI.lua_getref(L, luaReference);
                    int tblIdx = oldTop + 1;
                    LuaAPI.lua_pushnil(L);
                    while (LuaAPI.lua_next(L, tblIdx) != 0)
                    {
                        int keyIdx = oldTop + 2;
                        int valIdx = oldTop + 3;
                        LuaAPI.lua_pushvalue(L, keyIdx);
                        int keyCopyIdx = oldTop + 4;
                        try
                        {
                            if (CanReadKey<TKey>(translator, L, keyCopyIdx))
                            {
                                TKey key;
                                TValue val;
                                translator.Get(L, keyCopyIdx, out key);
                                translator.Get(L, valIdx, out val);
                                action(key, val);
                            }
                        }
                        finally
                        {
                            if (luaEnv.rawL != RealStatePtr.Zero)
                                LuaAPI.lua_settop(L, keyIdx);
                        }
                    }
                }
                finally
                {
                    if (luaEnv.rawL != RealStatePtr.Zero)
                        LuaAPI.lua_settop(L, oldTop);
                }
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        public int Length
        {
            get
            {
#if THREAD_SAFE || HOTFIX_ENABLE
                lock (luaEnv.luaEnvLock)
                {
#endif
                    var L = _L;
                    using (new TableFrame(L))
                    {
                        LuaAPI.lua_getref(L, luaReference);
                        return (int)LuaAPI.xlua_objlen(L, -1);
                    }
#if THREAD_SAFE || HOTFIX_ENABLE
                }
#endif
            }
        }

#if THREAD_SAFE || HOTFIX_ENABLE
        [Obsolete("not thread safe!", true)]
#endif
        public IEnumerable GetKeys()
        {
            var L = _L;
            var translator = luaEnv.translator;
            var keys = new List<object>();
            using (new TableFrame(L))
            {
                if (!LuaAPI.lua_checkstack(L, 4))
                    throw new Exception("stack overflow in LuaTable.GetKeys");
                int baseTop = LuaAPI.lua_gettop(L);
                LuaAPI.lua_getref(L, luaReference);
                int tblIdx = baseTop + 1;
                LuaAPI.lua_pushnil(L);
                while (LuaAPI.lua_next(L, tblIdx) != 0)
                {
                    int keyIdx = baseTop + 2;
                    LuaAPI.lua_pushvalue(L, keyIdx);
                    try
                    {
                        keys.Add(translator.GetObject(L, baseTop + 4));
                    }
                    finally
                    {
                        if (luaEnv.rawL != RealStatePtr.Zero)
                            LuaAPI.lua_settop(L, keyIdx);
                    }
                }
            }
            return keys;
        }

#if THREAD_SAFE || HOTFIX_ENABLE
        [Obsolete("not thread safe!", true)]
#endif
        public IEnumerable<T> GetKeys<T>()
        {
            var L = _L;
            var translator = luaEnv.translator;
            var keys = new List<T>();
            using (new TableFrame(L))
            {
                if (!LuaAPI.lua_checkstack(L, 4))
                    throw new Exception("stack overflow in LuaTable.GetKeys");
                int baseTop = LuaAPI.lua_gettop(L);
                LuaAPI.lua_getref(L, luaReference);
                int tblIdx = baseTop + 1;
                LuaAPI.lua_pushnil(L);
                while (LuaAPI.lua_next(L, tblIdx) != 0)
                {
                    int keyIdx = baseTop + 2;
                    LuaAPI.lua_pushvalue(L, keyIdx);
                    int keyCopyIdx = baseTop + 4;
                    try
                    {
                        if (CanReadKey<T>(translator, L, keyCopyIdx))
                        {
                            T v;
                            translator.Get(L, keyCopyIdx, out v);
                            keys.Add(v);
                        }
                    }
                    finally
                    {
                        if (luaEnv.rawL != RealStatePtr.Zero)
                            LuaAPI.lua_settop(L, keyIdx);
                    }
                }
            }
            return keys;
        }

        [Obsolete("use no boxing version: Get<TKey, TValue> !")]
        public T Get<T>(object key)
        {
            T ret;
            Get(key, out ret);
            return ret;
        }

        public TValue Get<TKey, TValue>(TKey key)
        {
            TValue ret;
            Get(key, out ret);
            return ret;
        }

        public TValue Get<TValue>(string key)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                var state = _L;
                var read = VmTable<string,TValue>.Read;
                TValue value;
                if (read == null || !TryRead(state,key,read,out value))
                    GetFallback(state,key,out value);
                return value;
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        void GetFallback<TKey, TValue>(RealStatePtr L, TKey key, out TValue value)
        {
            using (var frame = new TableFrame(L))
            {
                Lookup(L, key);
                ReadValue(L, out value);
            }
        }

        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.AggressiveInlining)]
        bool TryRead<TValue>(RealStatePtr state, string key, VmRead<TValue> read, out TValue value)
        {
            if (luaEnv.translator.HasCustomCaster(typeof(TValue)))
            {
                value = default(TValue);
                return false;
            }
            var token = luaEnv.translator.TableKey(state,key);
            if (token != IntPtr.Zero) return read(state,luaReference,token,out value)==1;
            value = default(TValue);
            return false;
        }

        void SetFallback<TKey, TValue>(RealStatePtr L, TKey key, TValue value)
        {
            using (var frame = new TableFrame(L))
            {
                LuaAPI.lua_getref(L, luaReference);
                luaEnv.translator.PushByType(L, key);
                luaEnv.translator.PushByType(L, value);
                if (LuaAPI.xlua_psettable(L, -3) != 0)
                    luaEnv.ThrowExceptionFromError(frame.Top);
            }
        }

        public void SetMetaTable(LuaTable metaTable)
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                var L = _L;
                using (new TableFrame(L))
                {
                    push(L);
                    if (metaTable == null)
                        LuaAPI.lua_pushnil(L);
                    else
                        metaTable.push(L);
                    LuaAPI.lua_setmetatable(L, -2);
                }
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        public T Cast<T>()
        {
            var L = _L;
            var translator = luaEnv.translator;
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
#endif
                using (new TableFrame(L))
                {
                    push(L);
                    return (T)translator.GetObject(L, -1, typeof(T));
                }
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        internal override void push(RealStatePtr L)
        {
            CheckState(L);
            LuaAPI.lua_getref(L, luaReference);
        }
        public override string ToString()
        {
            return "table :" + luaReference;
        }
    }
}
