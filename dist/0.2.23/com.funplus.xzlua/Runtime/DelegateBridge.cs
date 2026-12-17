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
using System.Runtime.InteropServices;

namespace XLua
{
    public abstract class DelegateBridgeBase : LuaBase
    {
        private Type firstKey = null;

        private Delegate firstValue = null;
        WeakReference listener;

        internal WeakReference Listener(Delegate value)
        {
            if (!ReferenceEquals(value, firstValue)) return null;
            return listener ?? (listener = new WeakReference(value));
        }

        private Dictionary<Type, Delegate> bindTo = null;

        protected int errorFuncRef;

        public DelegateBridgeBase(int reference, LuaEnv luaenv) : base(reference, luaenv)
        {
            errorFuncRef = luaenv.errorFuncRef;
        }

        public bool TryGetDelegate(Type key, out Delegate value)
        {
            if(key == firstKey)
            {
                value = firstValue;
                return true;
            }
            if (bindTo != null)
            {
                return bindTo.TryGetValue(key, out value);
            }
            value = null;
            return false;
        }

        public void AddDelegate(Type key, Delegate value)
        {
            if (key == firstKey)
            {
                throw new ArgumentException("An element with the same key already exists in the dictionary.");
            }

            if (firstKey == null && bindTo == null) // nothing 
            {
                firstKey = key;
                firstValue = value;
            }
            else if (firstKey != null && bindTo == null) // one key existed
            {
                bindTo = new Dictionary<Type, Delegate>();
                bindTo.Add(firstKey, firstValue);
                firstKey = null;
                firstValue = null;
                bindTo.Add(key, value);
            }
            else
            {
                bindTo.Add(key, value);
            }
        }

        public virtual Delegate GetDelegateByType(Type type)
        {
            return null;
        }
    }

    public static class HotfixDelegateBridge
    {
#if (UNITY_IPHONE || UNITY_TVOS) && !UNITY_EDITOR
        [DllImport("__Internal", CallingConvention = CallingConvention.Cdecl)]
        public static extern bool xlua_get_hotfix_flag(int idx);

        
        [DllImport("__Internal", CallingConvention = CallingConvention.Cdecl)]
        public static extern void xlua_set_hotfix_flag(int idx, bool flag);
#else
        public static bool xlua_get_hotfix_flag(int idx)
        {
            return (idx < DelegateBridge.DelegateBridgeList.Length) && (DelegateBridge.DelegateBridgeList[idx] != null);
        }
#endif

        public static DelegateBridge Get(int idx)
        {
            return DelegateBridge.DelegateBridgeList[idx];
        }

        public static void Set(int idx, DelegateBridge val)
        {
            if (idx >= DelegateBridge.DelegateBridgeList.Length)
            {
                DelegateBridge[] newList = new DelegateBridge[idx + 1];
                for (int i = 0; i < DelegateBridge.DelegateBridgeList.Length; i++)
                {
                    newList[i] = DelegateBridge.DelegateBridgeList[i];
                }
                DelegateBridge.DelegateBridgeList = newList;
            }
            DelegateBridge.DelegateBridgeList[idx] = val;
#if (UNITY_IPHONE || UNITY_TVOS) && !UNITY_EDITOR
            xlua_set_hotfix_flag(idx, val != null);
#endif
        }
    }

    public partial class DelegateBridge : DelegateBridgeBase
    {
        internal static DelegateBridge[] DelegateBridgeList = new DelegateBridge[0];

        public static bool Gen_Flag = SignatureCalls.ActiveId != null;

        public DelegateBridge(int reference, LuaEnv luaenv) : base(reference, luaenv)
        {
        }

        public void PCall(IntPtr L, int nArgs, int nResults, int errFunc)
        {
            if (LuaAPI.lua_pcall(L, nArgs, nResults, errFunc) != 0)
                luaEnv.ThrowExceptionFromError(errFunc - 1);
        }

#if HOTFIX_ENABLE

        private int _oldTop = 0;
        private int[] _stack = new int[4];
        private int _stackTop;

        public void InvokeSessionStart()
        {
            bool lockTaken = false;
            bool pushed = false;
            try
            {
                System.Threading.Monitor.Enter(luaEnv.luaEnvLock, ref lockTaken);
                var L = luaEnv.L;
                if (_stackTop == _stack.Length) Array.Resize(ref _stack, _stack.Length * 2);
                _stack[_stackTop++] = _oldTop;
                pushed = true;
                _oldTop = LuaAPI.lua_gettop(L);
                LuaAPI.load_error_func(L, luaEnv.errorFuncRef);
                LuaAPI.lua_getref(L, luaReference);
            }
            catch
            {
                if (pushed) _oldTop = _stack[--_stackTop];
                if (lockTaken) System.Threading.Monitor.Exit(luaEnv.luaEnvLock);
                throw;
            }
        }

        private void EndSessionSilent()
        {
            int prevTop = _oldTop;
            try
            {
                if (luaEnv.rawL != RealStatePtr.Zero)
                    LuaAPI.lua_settop(luaEnv.rawL, prevTop);
            }
            finally
            {
                if (_stackTop > 0) _oldTop = _stack[--_stackTop];
                System.Threading.Monitor.Exit(luaEnv.luaEnvLock);
            }
        }

        public void Invoke(int nRet)
        {
            int error;
            try
            {
                var L = luaEnv.L;
                error = LuaAPI.lua_pcall(L, LuaAPI.lua_gettop(L) - _oldTop - 2, nRet, _oldTop + 1);
            }
            catch
            {
                EndSessionSilent();
                throw;
            }
            if (error != 0)
            {
                var lastOldTop = _oldTop;
                _oldTop = _stack[--_stackTop];
                try
                {
                    luaEnv.ThrowExceptionFromError(lastOldTop);
                }
                finally
                {
                    System.Threading.Monitor.Exit(luaEnv.luaEnvLock);
                }
            }
        }

        public void InvokeSessionEnd()
        {
            try
            {
                LuaAPI.lua_settop(luaEnv.L, _oldTop);
            }
            finally
            {
                if (_stackTop > 0) _oldTop = _stack[--_stackTop];
                System.Threading.Monitor.Exit(luaEnv.luaEnvLock);
            }
        }

        public TResult InvokeSessionEndWithResult<TResult>()
        {
            try
            {
                var L = luaEnv.L;
                if (LuaAPI.lua_gettop(L) < _oldTop + 2)
                {
                    throw new InvalidOperationException("no result!");
                }
                TResult ret;
                luaEnv.translator.Get(L, _oldTop + 2, out ret);
                return ret;
            }
            finally
            {
                EndSessionSilent();
            }
        }

        public void InParam<T>(T p)
        {
            try
            {
                luaEnv.translator.PushByType(luaEnv.L, p);
            }
            catch
            {
                EndSessionSilent();
                throw;
            }
        }

        public void InParams<T>(T[] ps)
        {
            try
            {
                if (ps == null) return;
                var L = luaEnv.L;
                for (int i = 0; i < ps.Length; i++)
                {
                    luaEnv.translator.PushByType<T>(L, ps[i]);
                }
            }
            catch
            {
                EndSessionSilent();
                throw;
            }
        }

        //pos start from 0
        public void OutParam<TResult>(int pos, out TResult ret)
        {
            try
            {
                var L = luaEnv.L;
                if (LuaAPI.lua_gettop(L) < _oldTop + 2 + pos)
                {
                    throw new InvalidOperationException("no result in " + pos);
                }
                luaEnv.translator.Get(L, _oldTop + 2 + pos, out ret);
            }
            catch
            {
                EndSessionSilent();
                throw;
            }
        }
#endif
    }
}
