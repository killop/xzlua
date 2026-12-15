using System;
using Lua = XLua.LuaDLL.Lua;

namespace XLua
{
    public partial class ObjectTranslator
    {
        static bool CanReuse(string text)
        {
            if (text == null || text.Length > 40) return false;
            foreach (char c in text)
                if (c == 0 || c > 127) return false;
            return true;
        }

        // One Lua registry entry per direction, shared by the main thread
        // and its coroutines. No borrowed pointer survives a GC or a swap.
        struct ShortText
        {
            int root;
            string value;

            internal void Remember(IntPtr state, int index, string text)
            {
                if (!CanReuse(text)) return;
                Lua.lua_pushvalue(state, index);
                if (root == 0) root = Lua.luaL_ref(state);
                else Lua.xlua_rawseti(state, LuaIndexes.LUA_REGISTRYINDEX, root);
                value = text;
            }

            internal bool Push(IntPtr state, string text)
            {
                if (value == null || !ReferenceEquals(value, text)) return false;
                Lua.lua_getref(state, root);
                return true;
            }

            internal string Read(IntPtr state, int index)
            {
                if (index <= 0) return Lua.lua_tostring(state, index);
                if (value != null)
                {
                    Lua.lua_getref(state, root);
                    bool hit = Lua.lua_rawequal(state, index, -1) != 0;
                    Lua.lua_pop(state, 1);
                    if (hit) return value;
                }
                string text = Lua.lua_tostring(state, index);
                Remember(state, index, text);
                return text;
            }

            internal void Clear(IntPtr state)
            {
                if (root != 0) Lua.luaL_unref(state, LuaIndexes.LUA_REGISTRYINDEX, root);
                this = default;
            }
        }

        ShortText fromLua, toLua;

        string ReadShortText(IntPtr state, int index) => fromLua.Read(state, index);

        void WriteShortText(IntPtr state, string text)
        {
            if (toLua.Push(state, text)) return;
            Lua.lua_pushstring(state, text);
            toLua.Remember(state, -1, text);
        }

        internal void ReleaseText(IntPtr state)
        {
            fromLua.Clear(state);
            toLua.Clear(state);
        }
    }
}
