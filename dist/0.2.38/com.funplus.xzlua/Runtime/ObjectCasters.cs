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

using System.Collections;
using System.Collections.Generic;
using System;
using System.Reflection;

namespace XLua
{
    public delegate bool ObjectCheck(RealStatePtr L, int idx);

    public delegate object ObjectCast(RealStatePtr L, int idx, object target); // if target is null, will new one

    public class ObjectCheckers
    {
        Dictionary<Type, ObjectCheck> checkersMap = new Dictionary<Type, ObjectCheck>();
        ObjectTranslator translator;

        public ObjectCheckers(ObjectTranslator translator)
        {
            this.translator = translator;
            checkersMap[typeof(sbyte)] = Number;
            checkersMap[typeof(byte)] = Number;
            checkersMap[typeof(short)] = Number;
            checkersMap[typeof(ushort)] = Number;
            checkersMap[typeof(int)] = Number;
            checkersMap[typeof(uint)] = Number;
            checkersMap[typeof(long)] = int64Check;
            checkersMap[typeof(ulong)] = uint64Check;
            checkersMap[typeof(double)] = Number;
            checkersMap[typeof(char)] = Number;
            checkersMap[typeof(float)] = Number;
            checkersMap[typeof(decimal)] = decimalCheck;
            checkersMap[typeof(bool)] = boolCheck;
            checkersMap[typeof(string)] = strCheck;
            checkersMap[typeof(object)] = objectCheck;
            checkersMap[typeof(byte[])] = bytesCheck;
            checkersMap[typeof(IntPtr)] = intptrCheck;

            checkersMap[typeof(LuaTable)] = luaTableCheck;
            checkersMap[typeof(LuaFunction)] = luaFunctionCheck;
        }

        private static bool objectCheck(RealStatePtr L, int idx)
        {
            return true;
        }

        private bool luaTableCheck(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_isnil(L, idx) || LuaAPI.lua_istable(L, idx) || (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA && translator.SafeGetCSObj(L, idx) is LuaTable);
        }

        internal static readonly ObjectCheck Number = IsNumber;

        internal static bool IsNumber(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TNUMBER;
        }

        private bool decimalCheck(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TNUMBER || translator.IsDecimal(L, idx);
        }

        private bool strCheck(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TSTRING || LuaAPI.lua_isnil(L, idx);
        }

        private bool bytesCheck(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TSTRING || LuaAPI.lua_isnil(L, idx) ||
                (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA &&
                    (translator.SafeGetCSObj(L, idx) is byte[] || translator.MatchTableLikeUserdata(L, idx, typeof(byte[]))));
        }

        private bool boolCheck(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TBOOLEAN;
        }

        private bool int64Check(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TNUMBER || LuaAPI.lua_isint64(L, idx);
        }

        private bool uint64Check(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TNUMBER || LuaAPI.lua_isuint64(L, idx);
        }

        private bool luaFunctionCheck(RealStatePtr L, int idx)
        {
            return LuaAPI.lua_isnil(L, idx) || LuaAPI.lua_isfunction(L, idx) || (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA && translator.SafeGetCSObj(L, idx) is LuaFunction);
        }

        private bool intptrCheck(RealStatePtr L, int idx)
        {
            LuaTypes t = LuaAPI.lua_type(L, idx);
            if (t == LuaTypes.LUA_TLIGHTUSERDATA) return true;
            if (translator.HasCustomIntPtrReader)
            {
                return t == LuaTypes.LUA_TNIL || t == LuaTypes.LUA_TSTRING ||
                       t == LuaTypes.LUA_TTABLE || t == LuaTypes.LUA_TUSERDATA ||
                       t == LuaTypes.LUA_TFUNCTION || t == LuaTypes.LUA_TTHREAD;
            }
            return false;
        }

        public void AddChecker(Type type, ObjectCheck oc)
        {
            type = Nullable.GetUnderlyingType(type) ?? type;
            checkersMap[type] = oc;
        }

        private ObjectCheck genChecker(Type type)
        {
            return new InputCheck(translator, type).Check;
        }

        public ObjectCheck genNullableChecker(ObjectCheck oc)
        {
            return (RealStatePtr L, int idx) =>
            {
                return LuaAPI.lua_isnil(L, idx) || oc(L, idx);
            };
        }

        public ObjectCheck GetChecker(Type type)
        {
            if (type.IsByRef) type = type.GetElementType();

            Type underlyingType = Nullable.GetUnderlyingType(type);
            if (underlyingType != null)
            {
                return genNullableChecker(GetChecker(underlyingType));
            }
            ObjectCheck oc;
            if (!checkersMap.TryGetValue(type, out oc))
            {
                oc = genChecker(type);
                checkersMap.Add(type, oc);
            }
            return oc;
        }
    }

    public class ObjectCasters
    {
        Dictionary<Type, ObjectCast> castersMap = new Dictionary<Type, ObjectCast>();
        HashSet<Type> customCasterTypes;
        ObjectTranslator translator;

        public ObjectCasters(ObjectTranslator translator)
        {
            this.translator = translator;
            castersMap[typeof(char)] = charCaster;
            castersMap[typeof(sbyte)] = sbyteCaster;
            castersMap[typeof(byte)] = byteCaster;
            castersMap[typeof(short)] = shortCaster;
            castersMap[typeof(ushort)] = ushortCaster;
            castersMap[typeof(int)] = intCaster;
            castersMap[typeof(uint)] = uintCaster;
            castersMap[typeof(long)] = longCaster;
            castersMap[typeof(ulong)] = ulongCaster;
            castersMap[typeof(double)] = getDouble;
            castersMap[typeof(float)] = floatCaster;
            castersMap[typeof(decimal)] = decimalCaster;
            castersMap[typeof(bool)] = getBoolean;
            castersMap[typeof(string)] =  getString;
            castersMap[typeof(object)] = getObject;
            castersMap[typeof(byte[])] = getBytes;
            castersMap[typeof(IntPtr)] = getIntptr;
            //special type
            castersMap[typeof(LuaTable)] = getLuaTable;
            castersMap[typeof(LuaFunction)] = getLuaFunction;
        }

        private static object charCaster(RealStatePtr L, int idx, object target)
        {
            return (char)LuaAPI.xlua_tointeger(L, idx);
        }

        private static object sbyteCaster(RealStatePtr L, int idx, object target)
        {
            return (sbyte)LuaAPI.xlua_tointeger(L, idx);
        }

        private static object byteCaster(RealStatePtr L, int idx, object target)
        {
            return (byte)LuaAPI.xlua_tointeger(L, idx);
        }

        private static object shortCaster(RealStatePtr L, int idx, object target)
        {
            return (short)LuaAPI.xlua_tointeger(L, idx);
        }

        private static object ushortCaster(RealStatePtr L, int idx, object target)
        {
            return (ushort)LuaAPI.xlua_tointeger(L, idx);
        }

        private static object intCaster(RealStatePtr L, int idx, object target)
        {
            return LuaAPI.xlua_tointeger(L, idx);
        }

        private static object uintCaster(RealStatePtr L, int idx, object target)
        {
            return LuaAPI.xlua_touint(L, idx);
        }

        private static object longCaster(RealStatePtr L, int idx, object target)
        {
            return LuaAPI.lua_toint64(L, idx);
        }

        private static object ulongCaster(RealStatePtr L, int idx, object target)
        {
            return LuaAPI.lua_touint64(L, idx);
        }

        private static object getDouble(RealStatePtr L, int idx, object target)
        {
            return LuaAPI.lua_tonumber(L, idx);
        }

        private static object floatCaster(RealStatePtr L, int idx, object target)
        {
            return (float)LuaAPI.lua_tonumber(L, idx);
        }

        private object decimalCaster(RealStatePtr L, int idx, object target)
        {
            decimal ret;
            translator.Get(L, idx, out ret);
            return ret;
        }

        private static object getBoolean(RealStatePtr L, int idx, object target)
        {
            return LuaAPI.lua_toboolean(L, idx);
        }

        private static object getString(RealStatePtr L, int idx, object target)
        {
            return LuaAPI.lua_tostring(L, idx);
        }

        private object getBytes(RealStatePtr L, int idx, object target)
        {
            if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TSTRING) return LuaAPI.lua_tobytes(L, idx);
            var existing = translator.SafeGetCSObj(L, idx) as byte[];
            if (existing != null) return existing;
            if (!translator.MatchTableLikeUserdata(L, idx, typeof(byte[]))) return null;
            int n = LuaAPI.lua_gettop(L);
            idx = idx > 0 ? idx : n + idx + 1;
            uint len = LuaAPI.xlua_objlen(L, idx);
            byte[] ary = (target is byte[] tb && tb.Length == (int)len) ? tb : new byte[len];
            if (!LuaAPI.lua_checkstack(L, 4))
            {
                throw new Exception("stack overflow while cast to byte[]");
            }
            try
            {
                ObjectCast byteCaster = translator.HasCustomCaster(typeof(byte)) ? GetCaster(typeof(byte)) : null;
                for (int i = 0; i < len; ++i)
                {
                    LuaAPI.xlua_pushinteger(L, i + 1);
                    ReadIndexable(L, idx, true);
                    if (byteCaster != null)
                        ary[i] = (byte)byteCaster(L, n + 1, null);
                    else
                        ary[i] = (byte)LuaAPI.xlua_tointeger(L, n + 1);
                    LuaAPI.lua_pop(L, 1);
                }
            }
            finally
            {
                LuaAPI.lua_settop(L, n);
            }
            return ary;
        }

        private object getIntptr(RealStatePtr L, int idx, object target)
        {
            if (translator.TryCustomGet(L, idx, typeof(IntPtr), out object customObj)) return customObj;
            return LuaAPI.lua_touserdata(L, idx);
        }

        private object getObject(RealStatePtr L, int idx, object target)
        {
            //return translator.getObject(L, idx); //TODO: translator.getObject move to here??
            LuaTypes type = (LuaTypes)LuaAPI.lua_type(L, idx);
            switch (type)
            {
                case LuaTypes.LUA_TNUMBER:
                    {
                        if (LuaAPI.lua_isint64(L, idx))
                        {
                            return LuaAPI.lua_toint64(L, idx);
                        }
                        else if(LuaAPI.lua_isinteger(L, idx))
                        {
                            return LuaAPI.xlua_tointeger(L, idx);
                        }
                        else
                        {
                            return LuaAPI.lua_tonumber(L, idx);
                        }
                    }
                case LuaTypes.LUA_TSTRING:
                    {
                        return LuaAPI.lua_tostring(L, idx);
                    }
                case LuaTypes.LUA_TBOOLEAN:
                    {
                        return LuaAPI.lua_toboolean(L, idx);
                    }
                case LuaTypes.LUA_TTABLE:
                    {
                        return getLuaTable(L, idx, null);
                    }
                case LuaTypes.LUA_TFUNCTION:
                    {
                        return getLuaFunction(L, idx, null);
                    }
                case LuaTypes.LUA_TUSERDATA:
                    {
                        if (LuaAPI.lua_isint64(L, idx))
                        {
                            return LuaAPI.lua_toint64(L, idx);
                        }
                        else if(LuaAPI.lua_isuint64(L, idx))
                        {
                            return LuaAPI.lua_touint64(L, idx);
                        }
                        else
                        {
                            object obj = translator.SafeGetCSObj(L, idx);
                            return (obj is RawObject) ? (obj as RawObject).Target : obj;
                        }
                    }
                case LuaTypes.LUA_TLIGHTUSERDATA:
                    {
                        return LuaAPI.lua_touserdata(L, idx);
                    }
                default:
                    return null;
            }
        }

        private object getLuaTable(RealStatePtr L, int idx, object target)
        {
            if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA)
            {
                object obj = translator.SafeGetCSObj(L, idx);
                return (obj != null && obj is LuaTable) ? obj : null;
            }
            if (!LuaAPI.lua_istable(L, idx))
            {
                return null;
            }
            LuaAPI.lua_pushvalue(L, idx);
            return new LuaTable(LuaAPI.luaL_ref(L), translator.luaEnv);
        }

        private object getLuaFunction(RealStatePtr L, int idx, object target)
        {
            if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA)
            {
                object obj = translator.SafeGetCSObj(L, idx);
                return (obj != null && obj is LuaFunction) ? obj : null;
            }
            if (!LuaAPI.lua_isfunction(L, idx))
            {
                return null;
            }
            LuaAPI.lua_pushvalue(L, idx);
            return new LuaFunction(LuaAPI.luaL_ref(L), translator.luaEnv);
        }

        HashSet<Type> derivedCasterTypes;

        internal void InvalidateDerivedCasters()
        {
            if (derivedCasterTypes == null || derivedCasterTypes.Count == 0) return;
            foreach (var t in derivedCasterTypes)
            {
                if (customCasterTypes == null || !customCasterTypes.Contains(t))
                    castersMap.Remove(t);
            }
            derivedCasterTypes.Clear();
        }

        public void AddCaster(Type type, ObjectCast oc)
        {
            type = Nullable.GetUnderlyingType(type) ?? type;
            castersMap[type] = oc;
            if (customCasterTypes == null) customCasterTypes = new HashSet<Type>();
            customCasterTypes.Add(type);
            InvalidateDerivedCasters();
        }

        internal bool HasCustomCaster(Type type)
        {
            if (customCasterTypes == null || type == null) return false;
            type = Nullable.GetUnderlyingType(type) ?? type;
            return customCasterTypes.Contains(type);
        }

        internal bool HasAnyCustomCaster => customCasterTypes != null && customCasterTypes.Count > 0;

        internal static bool TryReadEnumValue(RealStatePtr L, int idx, Type type, out object result)
        {
            LuaTypes lua_type = LuaAPI.lua_type(L, idx);
            if (lua_type == LuaTypes.LUA_TSTRING)
            {
                result = Enum.Parse(type, LuaAPI.lua_tostring(L, idx));
                return true;
            }
            if (lua_type == LuaTypes.LUA_TNUMBER ||
                (lua_type == LuaTypes.LUA_TUSERDATA && (LuaAPI.lua_isint64(L, idx) || LuaAPI.lua_isuint64(L, idx))))
            {
                Type under = Enum.GetUnderlyingType(type);
                if (under == typeof(ulong))
                    result = Enum.ToObject(type, LuaAPI.lua_touint64(L, idx));
                else if (under == typeof(long))
                    result = Enum.ToObject(type, LuaAPI.lua_toint64(L, idx));
                else if (under == typeof(uint))
                    result = Enum.ToObject(type, unchecked((uint)LuaAPI.lua_toint64(L, idx)));
                else
                    result = Enum.ToObject(type, LuaAPI.xlua_tointeger(L, idx));
                return true;
            }
            result = null;
            return false;
        }

        internal static bool CanReadEnumKey(RealStatePtr L, int idx, Type type)
        {
            LuaTypes lua_type = LuaAPI.lua_type(L, idx);
            if (lua_type == LuaTypes.LUA_TNUMBER ||
                (lua_type == LuaTypes.LUA_TUSERDATA && (LuaAPI.lua_isint64(L, idx) || LuaAPI.lua_isuint64(L, idx))))
            {
                return true;
            }
            if (lua_type == LuaTypes.LUA_TSTRING)
            {
                string name = LuaAPI.lua_tostring(L, idx);
                if (string.IsNullOrEmpty(name)) return false;
                if (Enum.IsDefined(type, name)) return true;
                try
                {
                    Enum.Parse(type, name);
                    return true;
                }
                catch
                {
                    return false;
                }
            }
            return false;
        }

        static void ReadIndexable(RealStatePtr L, int idx, bool isTableLike)
        {
            if (isTableLike)
            {
                if (LuaAPI.xlua_pgettable(L, idx) != 0)
                    throw new Exception("get table-like userdata field error: " + LuaAPI.lua_tostring(L, -1));
            }
            else
            {
                LuaAPI.lua_rawget(L, idx);
            }
        }

        private ObjectCast genCaster(Type type)
        {
            ObjectCast fixTypeGetter = (RealStatePtr L, int idx, object target) =>
            {
                if (LuaAPI.lua_type(L, idx) == LuaTypes.LUA_TUSERDATA)
                {
                    object obj = translator.SafeGetCSObj(L, idx);
                    return (obj != null && type.IsAssignableFrom(obj.GetType())) ? obj : null;
                }
                return null;
            }; 

            if (typeof(Delegate).IsAssignableFrom(type))
            {
                return (RealStatePtr L, int idx, object target) =>
                {
                    object obj = fixTypeGetter(L, idx, target);
                    if (obj != null) return obj;

                    if (!LuaAPI.lua_isfunction(L, idx))
                    {
                        return null;
                    }

                    return translator.CreateDelegateBridge(L, type, idx);
                };
            }
            else if (typeof(DelegateBridgeBase).IsAssignableFrom(type))
            {
                return (RealStatePtr L, int idx, object target) =>
                {
                    object obj = fixTypeGetter(L, idx, target);
                    if (obj != null) return obj;

                    if (!LuaAPI.lua_isfunction(L, idx))
                    {
                        return null;
                    }

                    return translator.CreateDelegateBridge(L, null, idx);
                };
            }
            else if (type.IsInterface())
            {
                return (RealStatePtr L, int idx, object target) =>
                {
                    object obj = fixTypeGetter(L, idx, target);
                    if (obj != null) return obj;

                    if (!LuaAPI.lua_istable(L, idx))
                    {
                        return null;
                    }
                    return translator.CreateInterfaceBridge(L, type, idx);
                };
            }
            else if (type.IsEnum())
            {
                return (RealStatePtr L, int idx, object target) =>
                {
                    object obj = fixTypeGetter(L, idx, target);
                    if (obj != null) return obj;

                    if (TryReadEnumValue(L, idx, type, out object enumVal))
                        return enumVal;
                    throw new InvalidCastException("invalid value for enum " + type);
                };
            }
            else if (type.IsArray)
            {
                return (RealStatePtr L, int idx, object target) =>
                {
                    object obj = fixTypeGetter(L, idx, target);
                    if (obj != null) return obj;

                    bool isTable = LuaAPI.lua_istable(L, idx);
                    bool isTableLike = !isTable && translator.MatchTableLikeUserdata(L, idx, type);
                    if (!isTable && !isTableLike)
                    {
                        return null;
                    }

                    int n = LuaAPI.lua_gettop(L);
                    idx = idx > 0 ? idx : n + idx + 1;// abs of index
                    uint len = LuaAPI.xlua_objlen(L, idx);
                    Type et = type.GetElementType();
                    ObjectCast elementCaster = GetCaster(et);
                    Array ary = target == null ? Array.CreateInstance(et, (int)len) : target as Array;
                    if (!LuaAPI.lua_checkstack(L, isTableLike ? 4 : 1))
                    {
                        throw new Exception("stack overflow while cast to Array");
                    }
                    try
                    {
                        bool hasCustomElem = translator.HasCustomCaster(et);
                        for (int i = 0; i < len; ++i)
                        {
                            if (isTableLike) LuaAPI.xlua_pushinteger(L, i + 1);
                            else LuaAPI.lua_pushnumber(L, i + 1);
                            ReadIndexable(L, idx, isTableLike);
                            if (et.IsPrimitive())
                            {
                                if (hasCustomElem || !StaticLuaCallbacks.TryPrimitiveArraySet(type, L, ary, i, n + 1))
                                {
                                    ary.SetValue(elementCaster(L, n + 1, null), i);
                                }
                            }
                            else
                            {
                                if (hasCustomElem || InternalGlobals.genTryArraySetPtr == null
                                    || !InternalGlobals.genTryArraySetPtr(type, L, translator, ary, i, n + 1))
                                {
                                    ary.SetValue(elementCaster(L, n + 1, null), i);
                                }
                            }
                            LuaAPI.lua_pop(L, 1);
                        }
                    }
                    finally
                    {
                        LuaAPI.lua_settop(L, n);
                    }
                    return ary;
                };
            }
            else if (typeof(IList).IsAssignableFrom(type) && type.IsGenericType())
            {
                Type elementType = type.GetGenericArguments()[0];
                int elemCodecVer = translator.codecVersion;
                ObjectCast elementCaster = GetCaster(elementType);

                return (RealStatePtr L, int idx, object target) =>
                {
                    if (elemCodecVer != translator.codecVersion)
                    {
                        elemCodecVer = translator.codecVersion;
                        elementCaster = GetCaster(elementType);
                    }
                    object obj = fixTypeGetter(L, idx, target);
                    if (obj != null) return obj;

                    bool isTable = LuaAPI.lua_istable(L, idx);
                    bool isTableLike = !isTable && translator.MatchTableLikeUserdata(L, idx, type);
                    if (!isTable && !isTableLike)
                    {
                        return null;
                    }

                    obj = target == null ? Activator.CreateInstance(type) : target;
                    int n = LuaAPI.lua_gettop(L);
                    idx = idx > 0 ? idx : n + idx + 1;// abs of index
                    IList list = obj as IList;


                    uint len = LuaAPI.xlua_objlen(L, idx);
                    if (!LuaAPI.lua_checkstack(L, isTableLike ? 4 : 1))
                    {
                        throw new Exception("stack overflow while cast to IList");
                    }
                    Type elemCore = Nullable.GetUnderlyingType(elementType) ?? elementType;
                    bool elemUsesDirectCast = elemCore.IsEnum() || translator.HasCustomCaster(elemCore);
                    try
                    {
                        for (int i = 0; i < len; ++i)
                        {
                            if (isTableLike) LuaAPI.xlua_pushinteger(L, i + 1);
                            else LuaAPI.lua_pushnumber(L, i + 1);
                            ReadIndexable(L, idx, isTableLike);
                            if (elemUsesDirectCast || translator.Assignable(L, n + 1, elementType))
                            {
                                object converted;
                                try
                                {
                                    object prev = (i < list.Count && target != null) ? list[i] : null;
                                    converted = elementCaster(L, n + 1, prev);
                                }
                                catch (Exception e)
                                {
                                    throw new InvalidCastException(
                                        "cannot cast list element #" + (i + 1) + " to " + elementType + ": " + e.Message, e);
                                }
                                if (i < list.Count && target != null)
                                    list[i] = converted;
                                else
                                    list.Add(converted);
                            }
                            LuaAPI.lua_pop(L, 1);
                        }
                    }
                    finally
                    {
                        LuaAPI.lua_settop(L, n);
                    }
                    return obj;
                };
            }
            else if (typeof(IDictionary).IsAssignableFrom(type) && type.IsGenericType())
            {
                Type keyType = type.GetGenericArguments()[0];
                Type valueType = type.GetGenericArguments()[1];
                int dicCodecVer = translator.codecVersion;
                ObjectCast keyCaster = GetCaster(keyType);
                ObjectCast valueCaster = GetCaster(valueType);

                return (RealStatePtr L, int idx, object target) =>
                {
                    if (dicCodecVer != translator.codecVersion)
                    {
                        dicCodecVer = translator.codecVersion;
                        keyCaster = GetCaster(keyType);
                        valueCaster = GetCaster(valueType);
                    }
                    object obj = fixTypeGetter(L, idx, target);
                    if (obj != null) return obj;

                    bool isTable = LuaAPI.lua_istable(L, idx);
                    bool isTableLike = !isTable && translator.MatchTableLikeUserdata(L, idx, type);
                    if (!isTable && !isTableLike)
                    {
                        return null;
                    }

                    IDictionary dic = (target == null ? Activator.CreateInstance(type) : target) as IDictionary;
                    int n = LuaAPI.lua_gettop(L);
                    idx = idx > 0 ? idx : n + idx + 1;// abs of index

                    if (!LuaAPI.lua_checkstack(L, isTableLike ? 8 : 3))
                    {
                        throw new Exception("stack overflow while cast to IDictionary");
                    }
                    Type keyCore = Nullable.GetUnderlyingType(keyType) ?? keyType;
                    Type valCore = Nullable.GetUnderlyingType(valueType) ?? valueType;
                    bool keyDirect = keyCore.IsEnum() || translator.HasCustomCaster(keyCore);
                    bool valDirect = valCore.IsEnum() || translator.HasCustomCaster(valCore);
                    void InsertEntry(int kSlot, int vSlot)
                    {
                        bool keyOk = keyDirect || translator.Assignable(L, kSlot, keyType);
                        bool valOk = valDirect || translator.Assignable(L, vSlot, valueType);
                        if (keyOk && valOk)
                        {
                            object k;
                            try
                            {
                                k = keyCaster(L, kSlot, null);
                            }
                            catch (Exception e)
                            {
                                throw new InvalidCastException(
                                    "cannot cast dictionary key to " + keyType + ": " + e.Message, e);
                            }
                            try
                            {
                                dic[k] = valueCaster(L, vSlot, !dic.Contains(k) ? null : dic[k]);
                            }
                            catch (Exception e)
                            {
                                throw new InvalidCastException(
                                    "cannot cast dictionary value for key [" + k + "] to " + valueType + ": " + e.Message, e);
                            }
                        }
                    }
                    try
                    {
                        if (isTable)
                        {
                            LuaAPI.lua_pushnil(L);
                            while (LuaAPI.lua_next(L, idx) != 0)
                            {
                                int keyIdx = n + 1;
                                int valIdx = n + 2;
                                LuaAPI.lua_pushvalue(L, keyIdx);
                                int keyCopyIdx = n + 3;
                                try
                                {
                                    InsertEntry(keyCopyIdx, valIdx);
                                }
                                finally
                                {
                                    LuaAPI.lua_settop(L, keyIdx); // pops copy + value, preserves untouched key for lua_next
                                }
                            }
                        }
                        else
                        {
                            bool hasPairs = false;
                            if (LuaAPI.lua_getmetatable(L, idx) != 0)
                            {
                                LuaAPI.xlua_pushasciistring(L, "__pairs");
                                LuaAPI.lua_rawget(L, -2);
                                LuaAPI.lua_remove(L, -2);
                                if (!LuaAPI.lua_isnil(L, -1)) hasPairs = true;
                                else LuaAPI.lua_pop(L, 1);
                            }
                            if (hasPairs)
                            {
                                LuaAPI.lua_pushvalue(L, idx);
                                if (LuaAPI.lua_pcall(L, 1, 3, 0) != 0)
                                    throw new Exception("pairs error while cast to IDictionary: " + LuaAPI.lua_tostring(L, -1));
                                int iterIdx = n + 1, stateIdx = n + 2, ctrlIdx = n + 3;
                                while (true)
                                {
                                    LuaAPI.lua_pushvalue(L, iterIdx);
                                    LuaAPI.lua_pushvalue(L, stateIdx);
                                    LuaAPI.lua_pushvalue(L, ctrlIdx);
                                    if (LuaAPI.lua_pcall(L, 2, 2, 0) != 0)
                                        throw new Exception("iterate error while cast to IDictionary: " + LuaAPI.lua_tostring(L, -1));
                                    int nextKeyIdx = n + 4, nextValIdx = n + 5;
                                    if (LuaAPI.lua_isnil(L, nextKeyIdx)) break;
                                    LuaAPI.lua_pushvalue(L, nextKeyIdx);
                                    LuaAPI.lua_replace(L, ctrlIdx);
                                    try
                                    {
                                        InsertEntry(nextKeyIdx, nextValIdx);
                                    }
                                    finally
                                    {
                                        LuaAPI.lua_settop(L, ctrlIdx);
                                    }
                                }
                            }
                            else
                            {
                                uint len = LuaAPI.xlua_objlen(L, idx);
                                for (int i = 0; i < len; ++i)
                                {
                                    LuaAPI.xlua_pushinteger(L, i + 1);
                                    LuaAPI.xlua_pushinteger(L, i + 1);
                                    ReadIndexable(L, idx, true);
                                    try
                                    {
                                        InsertEntry(n + 1, n + 2);
                                    }
                                    finally
                                    {
                                        LuaAPI.lua_settop(L, n);
                                    }
                                }
                            }
                        }
                    }
                    finally
                    {
                        LuaAPI.lua_settop(L, n);
                    }
                    return dic;
                };
            }
            else if ((type.IsClass() && type.GetConstructor(System.Type.EmptyTypes) != null) || (type.IsValueType() && !type.IsEnum())) //class has default construtor
            {
                var writableFields = new List<FieldInfo>();
                var seenFieldNames = new HashSet<string>(StringComparer.Ordinal);
                for (Type cur = type; cur != null && cur != typeof(object); cur = cur.BaseType())
                {
                    var declared = cur.GetFields(BindingFlags.DeclaredOnly | BindingFlags.Public | BindingFlags.Instance);
                    for (int fi = 0; fi < declared.Length; ++fi)
                    {
                        var f = declared[fi];
                        if (!seenFieldNames.Add(f.Name)) continue;
                        if (f.IsInitOnly || f.IsLiteral) continue;
                        writableFields.Add(f);
                    }
                }
                FieldInfo[] fields = writableFields.ToArray();
                return (RealStatePtr L, int idx, object target) =>
                {
                    object obj = fixTypeGetter(L, idx, target);
                    if (obj != null) return obj;

                    bool isTable = LuaAPI.lua_istable(L, idx);
                    bool isTableLike = !isTable && translator.MatchTableLikeUserdata(L, idx, type);
                    if (!isTable && !isTableLike)
                    {
                        return null;
                    }

                    if (isTable && target == null && translator.TryCustomGet(L, idx, type, out object customObj))
                    {
                        return customObj;
                    }

                    obj = target == null ? Activator.CreateInstance(type) : target;

                    int n = LuaAPI.lua_gettop(L);
                    idx = idx > 0 ? idx : n + idx + 1;// abs of index
                    if (!LuaAPI.lua_checkstack(L, isTableLike ? 4 : 1))
                    {
                        throw new Exception("stack overflow while cast to " + type);
                    }
                    /*foreach (PropertyInfo prop in type.GetProperties())
                    {
                        var _setMethod = prop.GetSetMethod();

                        if (_setMethod == null ||
                            _setMethod.IsPrivate)
                        {
                            continue;
                        }

                        LuaAPI.xlua_pushasciistring(L, prop.Name);
                        LuaAPI.lua_rawget(L, idx);
                        if (!LuaAPI.lua_isnil(L, -1))
                        {
                            try
                            {
                                prop.SetValue(obj, GetCaster(prop.PropertyType)(L, n + 1,
                                    target == null || prop.PropertyType.IsPrimitive() || prop.PropertyType == typeof(string) ? null : prop.GetValue(obj, null)), null);
                            }
                            catch (Exception e)
                            {
                                throw new Exception("exception in tran " + prop.Name + ", msg=" + e.Message);
                            }
                        }
                        LuaAPI.lua_pop(L, 1);
                    }*/
                    try
                    {
                        for (int fi = 0; fi < fields.Length; ++fi)
                        {
                            FieldInfo field = fields[fi];
                            LuaAPI.xlua_pushasciistring(L, field.Name);
                            ReadIndexable(L, idx, isTableLike);
                            if (!LuaAPI.lua_isnil(L, -1))
                            {
                                try
                                {
                                    field.SetValue(obj, GetCaster(field.FieldType)(L, n + 1,
                                            target == null || field.FieldType.IsPrimitive() || field.FieldType == typeof(string) ? null : field.GetValue(obj)));
                                }
                                catch (Exception e)
                                {
                                    throw new Exception("exception in tran " + field.Name + ", msg=" + e.Message);
                                }
                            }
                            LuaAPI.lua_pop(L, 1);
                        }
                    }
                    finally
                    {
                        LuaAPI.lua_settop(L, n);
                    }

                    return obj;
                };
            }
            else
            {
                return fixTypeGetter;
            }
        }

        ObjectCast genNullableCaster(ObjectCast oc)
        {
            return (RealStatePtr L, int idx, object target) =>
            {
                if (LuaAPI.lua_isnil(L, idx))
                {
                    return null;
                }
                else
                {
                    return oc(L, idx, target);
                }
            };
        }

        public ObjectCast GetCaster(Type type)
        {
            if (type.IsByRef) type = type.GetElementType();

            Type underlyingType = Nullable.GetUnderlyingType(type);
            if (underlyingType != null)
            {
                return genNullableCaster(GetCaster(underlyingType)); 
            }
            ObjectCast oc;
            if (!castersMap.TryGetValue(type, out oc))
            {
                oc = genCaster(type);
                castersMap.Add(type, oc);
                if (derivedCasterTypes == null) derivedCasterTypes = new HashSet<Type>();
                derivedCasterTypes.Add(type);
            }
            return oc;
        }
    }
}
