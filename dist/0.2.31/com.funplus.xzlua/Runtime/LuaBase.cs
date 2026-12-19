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

namespace XLua
{
    public abstract class LuaBase : IDisposable
    {
        protected bool disposed;
        internal bool IsDisposed => disposed;
        private int cachedHashCode;
        private bool hasCachedHashCode;
        protected readonly int luaReference;
        protected readonly LuaEnv luaEnv;

        protected int _errorFuncRef { get { return luaEnv.errorFuncRef; } }
        protected RealStatePtr _L
        {
            get
            {
                if (disposed) throw new ObjectDisposedException(GetType().Name);
                return luaEnv.L;
            }
        }
        protected RealStatePtr _rawL { get { return luaEnv.rawL; } }
        protected ObjectTranslator _translator { get { return luaEnv.translator; } }
#if THREAD_SAFE || HOTFIX_ENABLE
        protected object _envLock { get { return luaEnv.luaEnvLock; } }
#endif

        public LuaBase(int reference, LuaEnv luaenv)
        {
            luaReference = reference;
            luaEnv = luaenv;
        }

        ~LuaBase()
        {
            Dispose(false);
        }

        public void Dispose()
        {
            Dispose(true);
            GC.SuppressFinalize(this);
        }

        public virtual void Dispose(bool disposeManagedResources)
        {
            if (!disposed)
            {
                if (luaReference != 0)
                {
                    bool is_delegate = this is DelegateBridgeBase;
                    if (disposeManagedResources)
                    {
                        if (luaEnv == null || luaEnv.rawL == RealStatePtr.Zero)
                        {
                            disposed = true;
                            return;
                        }
#if THREAD_SAFE || HOTFIX_ENABLE
                        lock (luaEnv.luaEnvLock)
                        {
#endif
                            if (!disposed)
                            {
                                if (luaEnv.rawL != RealStatePtr.Zero && luaEnv.translator != null)
                                    luaEnv.translator.ReleaseLuaBase(luaEnv.L, luaReference, is_delegate);
                                disposed = true;
                            }
#if THREAD_SAFE || HOTFIX_ENABLE
                        }
#endif
                        return;
                    }
                    else // Finalizer thread: NEVER acquire luaEnv.luaEnvLock (prevents lock inversion with GC.WaitForPendingFinalizers)
                    {
                        if (luaEnv != null)
                            luaEnv.equeueGCAction(new LuaEnv.GCAction { Reference = luaReference, IsDelegate = is_delegate });
                    }
                }
                disposed = true;
            }
        }

        public override bool Equals(object o)
        {
            if (ReferenceEquals(this, o)) return true;
            if (o != null && this.GetType() == o.GetType())
            {
                LuaBase rhs = (LuaBase)o;
                if (disposed || rhs.disposed)
                    return false;
                if (luaEnv == null || rhs.luaEnv == null ||
                    luaEnv.rawL == RealStatePtr.Zero || rhs.luaEnv.rawL == RealStatePtr.Zero)
                    return false;
#if THREAD_SAFE || HOTFIX_ENABLE
                lock (luaEnv.luaEnvLock)
                {
#endif
                    if (disposed || rhs.disposed)
                        return false;
                    if (luaEnv.rawL == RealStatePtr.Zero || rhs.luaEnv.rawL == RealStatePtr.Zero)
                        return false;
                    var L = luaEnv.L;
                    if (L != rhs.luaEnv.L)
                        return false;
                    int top = LuaAPI.lua_gettop(L);
                    LuaAPI.lua_getref(L, rhs.luaReference);
                    LuaAPI.lua_getref(L, luaReference);
                    int equal = LuaAPI.lua_rawequal(L, -1, -2);
                    LuaAPI.lua_settop(L, top);
                    return (equal != 0);
#if THREAD_SAFE || HOTFIX_ENABLE
                }
#endif
            }
            else return false;
        }

        public override int GetHashCode()
        {
            if (hasCachedHashCode)
                return cachedHashCode;
            if (disposed || luaEnv == null || luaEnv.rawL == RealStatePtr.Zero)
            {
                cachedHashCode = luaReference;
                hasCachedHashCode = true;
                return cachedHashCode;
            }
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnv.luaEnvLock)
            {
                if (hasCachedHashCode)
                    return cachedHashCode;
                if (disposed || luaEnv == null || luaEnv.rawL == RealStatePtr.Zero)
                {
                    cachedHashCode = luaReference;
                    hasCachedHashCode = true;
                    return cachedHashCode;
                }
#endif
                var L = luaEnv.L;
                LuaAPI.lua_getref(L, luaReference);
                var pointer = LuaAPI.lua_topointer(L, -1);
                LuaAPI.lua_pop(L, 1);
                cachedHashCode = pointer.GetHashCode();
                hasCachedHashCode = true;
                return cachedHashCode;
#if THREAD_SAFE || HOTFIX_ENABLE
            }
#endif
        }

        internal void CheckState(RealStatePtr L)
        {
            if (disposed)
                throw new ObjectDisposedException(GetType().Name);
            if (luaEnv == null || luaEnv.rawL == RealStatePtr.Zero)
                throw new InvalidOperationException("LuaEnv has been disposed");
            if (L == luaEnv.rawL) return;
            var targetTranslator = ObjectTranslatorPool.Instance.Find(L);
            if (!ReferenceEquals(targetTranslator, luaEnv.translator))
                throw new InvalidOperationException("Cannot use a " + GetType().Name + " from a different LuaEnv!");
        }

        internal virtual void push(RealStatePtr L)
        {
            CheckState(L);
            LuaAPI.lua_getref(L, luaReference);
        }
    }
}
