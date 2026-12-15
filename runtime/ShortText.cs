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

        struct ShortText
        {
            int root;
            string value;
            IntPtr key;

            internal void Remember(IntPtr state, int index, string text, IntPtr address)
            {
                Lua.lua_pushvalue(state, index);
                if (root == 0) root = Lua.luaL_ref(state);
                else Lua.xlua_rawseti(state, LuaIndexes.LUA_REGISTRYINDEX, root);
                value = text;
                key = address;
            }

            internal bool Push(IntPtr state, string text)
            {
                if (value == null || !ReferenceEquals(value, text)) return false;
                Lua.lua_getref(state, root);
                return true;
            }

            internal string Read(IntPtr state, int index, IntPtr address)
            {
                // The registry holds the exact Lua value, including non-interned
                // strings. The address only selects a slot and is never dereferenced.
                if (key == address && value != null)
                {
                    Lua.lua_getref(state, root);
                    bool hit = Lua.lua_rawequal(state, index, -1) != 0;
                    Lua.lua_pop(state, 1);
                    if (hit) return value;
                }
                string text = Lua.lua_tostring(state, index);
                if (text != null) Remember(state, index, text, address);
                return text;
            }

            internal void Clear(IntPtr state)
            {
                if (root != 0) Lua.luaL_unref(state, LuaIndexes.LUA_REGISTRYINDEX, root);
                this = default;
            }
        }

        ShortText[] fromLua;
        ShortText toLua;

        string ReadShortText(IntPtr state, int index)
        {
            if (index <= 0) return Lua.lua_tostring(state, index);
            IntPtr address = Lua.lua_tolstring(state, index, out IntPtr bytes);
            if (address == IntPtr.Zero) return null;
            if (bytes.ToInt64() > 256) return Lua.lua_tostring(state, index);
            if (fromLua == null) fromLua = new ShortText[256];
            uint hash = unchecked((uint)(address.ToInt64() >> 3) * 2654435761u);
            return fromLua[hash >> 24].Read(state, index, address);
        }

        void WriteShortText(IntPtr state, string text)
        {
            if (toLua.Push(state, text)) return;
            Lua.lua_pushstring(state, text);
            if (CanReuse(text)) toLua.Remember(state, -1, text, IntPtr.Zero);
        }

        internal void ReleaseText(IntPtr state)
        {
            if (fromLua != null)
            {
                for (int i = 0; i < fromLua.Length; i++) fromLua[i].Clear(state);
                fromLua = null;
            }
            toLua.Clear(state);
        }
    }
}
