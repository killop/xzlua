using System;
using System.Text;
using Lua = XLua.LuaDLL.Lua;

namespace XLua
{
    public partial class ObjectTranslator
    {
        // Field results use Lua's interned string cache. Argument conversion
        // also supports longer strings, with a separate bounded working set.
        static bool CanReuse(string text) => text != null && text.Length <= 40 &&
            Encoding.UTF8.GetByteCount(text) <= 40;

        sealed class ShortTextTable
        {
            internal const int Capacity = 256;
            const int Ways = 4;

            readonly int[] roots = new int[Capacity];
            readonly string[] values = new string[Capacity];
            readonly IntPtr[] keys = new IntPtr[Capacity];

            void Remember(int slot, IntPtr state, int index, string text, IntPtr address)
            {
                Lua.lua_pushvalue(state, index);
                if (roots[slot] == 0) roots[slot] = Lua.luaL_ref(state);
                else Lua.xlua_rawseti(state, LuaIndexes.LUA_REGISTRYINDEX, roots[slot]);
                values[slot] = text;
                keys[slot] = address;
            }

            // As in XZTextCache, use two sets without expanding the
            // cache. A collision in the first set must not evict a hot key
            // while its alternate set still has room.
            internal string Read(IntPtr state, int index, IntPtr address)
            {
                uint hash = unchecked((uint)(address.ToInt64() >> 3) * 2654435761u);
                int first = (int)(hash >> 24) & ~(Ways - 1);
                int second = first ^ ((((int)(hash >> 12) | 1) * Ways) & (Capacity - 1));
                int slot = -1;
                for (int i=0; i<Ways; ++i)
                {
                    int a = first+i, b = second+i;
                    if (keys[a] == address) { slot = a; break; }
                    if (keys[b] == address) { slot = b; break; }
                    if (slot < 0)
                    {
                        if (roots[a] == 0) slot = a;
                        else if (roots[b] == 0) slot = b;
                    }
                }
                if (slot >= 0 && keys[slot] == address)
                {
                    // Keep and check the registry root even for long strings.
                    Lua.lua_getref(state,roots[slot]);
                    bool hit = Lua.lua_rawequal(state,index,-1) != 0;
                    Lua.lua_pop(state,1);
                    if (hit) return values[slot];
                }
                string text = Lua.lua_tostring(state, index);
                if (text == null) return null;
                if (slot < 0)
                {
                    slot = first + Ways;
                    int oldestRoot = roots[first];
                    string oldestVal = values[first];
                    IntPtr oldestKey = keys[first];
                    for (int j = first; j < slot - 1; ++j)
                    {
                        roots[j] = roots[j + 1];
                        values[j] = values[j + 1];
                        keys[j] = keys[j + 1];
                    }
                    --slot;
                    roots[slot] = oldestRoot;
                    values[slot] = oldestVal;
                    keys[slot] = oldestKey;
                }
                Remember(slot, state, index, text, address);
                return text;
            }

            internal void Clear(IntPtr state)
            {
                for (int i = 0; i < Capacity; ++i)
                {
                    if (roots[i] != 0) Lua.luaL_unref(state, LuaIndexes.LUA_REGISTRYINDEX, roots[i]);
                    roots[i] = 0;
                    values[i] = null;
                    keys[i] = IntPtr.Zero;
                }
            }
        }

        ShortTextTable fromLua;
        int toLuaRoot;
        string toLuaValue;

        string ReadShortText(IntPtr state, int index)
        {
            if (index <= 0) return Lua.lua_tostring(state, index);
            IntPtr address = Lua.lua_tolstring(state, index, out IntPtr bytes);
            if (address == IntPtr.Zero) return null;
            if (bytes.ToInt64() > 256) return Lua.lua_tostring(state, index);
            if (fromLua == null) fromLua = new ShortTextTable();
            return fromLua.Read(state, index, address);
        }

        void WriteShortText(IntPtr state, string text)
        {
            if (toLuaValue != null && ReferenceEquals(toLuaValue, text))
            {
                Lua.lua_getref(state, toLuaRoot);
                return;
            }
            Lua.lua_pushstring(state, text);
            if (!CanReuse(text)) return;
            Lua.lua_pushvalue(state, -1);
            if (toLuaRoot == 0) toLuaRoot = Lua.luaL_ref(state);
            else Lua.xlua_rawseti(state, LuaIndexes.LUA_REGISTRYINDEX, toLuaRoot);
            toLuaValue = text;
        }

        internal void ReleaseText(IntPtr state)
        {
            if (fromLua != null)
            {
                fromLua.Clear(state);
                fromLua = null;
            }
            if (toLuaRoot != 0) Lua.luaL_unref(state, LuaIndexes.LUA_REGISTRYINDEX, toLuaRoot);
            toLuaRoot = 0;
            toLuaValue = null;
        }
    }
}
