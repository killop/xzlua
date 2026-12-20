using System;
using LuaAPI = XLua.LuaDLL.Lua;

namespace XLua
{
    public partial class LuaEnv
    {
        /// <summary>Allow Tick to advance the running Lua collector on heap growth.
        /// Disable for applications that schedule all incremental work themselves.</summary>
        public bool GcOnGrowth { get; set; } = true;

        // Finalizable userdata stay live through the sweep that queues them.
        // With a steady stream of them, Lua 5.3's next pause can grow every cycle.
        // Account for net growth, not the size of the project's live graph.
        const int GrowthKiB = 128;
        const int MaxStepKiB = 4096;
        const int WorkPerKiB = 4;
        int gcAnchor, gcStepRef, gcManualRef;
        bool stepping;

        // Keep private functions per state resolved before user initialization.
        // Protected Lua calls keep Lua stack depth and paused gcrunning state intact
        // even when a __gc finalizer raises an error.
        static readonly byte[] StepChunk = System.Text.Encoding.ASCII.GetBytes(@"
local gc = collectgarbage
return function(kb)
    if not gc or not gc('isrunning') then return false end
    if not gc('step', 0) then gc('step', kb) end
    return true
end");

        static readonly byte[] ManualGcChunk = System.Text.Encoding.ASCII.GetBytes(@"
local gc, p, err = collectgarbage, pcall, error
return function(mode, arg)
    if not gc then return false end
    local running = gc('isrunning')
    local ok, res
    if mode == 0 then
        ok, res = p(gc, 'collect')
    else
        ok, res = p(gc, 'step', arg)
    end
    if not running and gc('isrunning') then gc('stop') end
    if not ok then err(res, 0) end
    return res
end");

        void InitializePacing()
        {
            int top = LuaAPI.lua_gettop(rawL);
            try
            {
                if (LuaAPI.xluaL_loadbuffer(rawL, StepChunk, StepChunk.Length, "@XZLua/GcStep") != 0 ||
                    LuaAPI.lua_pcall(rawL, 0, 1, 0) != 0)
                    ThrowExceptionFromError(top);
                gcStepRef = LuaAPI.luaL_ref(rawL);

                if (LuaAPI.xluaL_loadbuffer(rawL, ManualGcChunk, ManualGcChunk.Length, "@XZLua/GcManual") != 0 ||
                    LuaAPI.lua_pcall(rawL, 0, 1, 0) != 0)
                    ThrowExceptionFromError(top);
                gcManualRef = LuaAPI.luaL_ref(rawL);
                gcAnchor = Memroy;
            }
            finally
            {
                if (rawL != IntPtr.Zero)
                    LuaAPI.lua_settop(rawL, top);
            }
        }

        internal void RunFullGcProtected()
        {
            var _L = L;
            int top = LuaAPI.lua_gettop(_L);
            try
            {
                if (gcManualRef != 0)
                {
                    LuaAPI.lua_getref(_L, gcManualRef);
                    LuaAPI.xlua_pushinteger(_L, 0);
                    LuaAPI.xlua_pushinteger(_L, 0);
                    if (LuaAPI.lua_pcall(_L, 2, 0, 0) != 0)
                        ThrowExceptionFromError(top);
                }
                else
                {
                    LuaAPI.lua_gc(_L, LuaGCOptions.LUA_GCCOLLECT, 0);
                }
            }
            finally
            {
                if (rawL != IntPtr.Zero)
                    LuaAPI.lua_settop(_L, top);
            }
        }

        internal bool RunGcStepProtected(int data)
        {
            var _L = L;
            int top = LuaAPI.lua_gettop(_L);
            try
            {
                if (gcManualRef != 0)
                {
                    LuaAPI.lua_getref(_L, gcManualRef);
                    LuaAPI.xlua_pushinteger(_L, 1);
                    LuaAPI.xlua_pushinteger(_L, data);
                    if (LuaAPI.lua_pcall(_L, 2, 1, 0) != 0)
                        ThrowExceptionFromError(top);
                    return LuaAPI.lua_toboolean(_L, -1);
                }
                return LuaAPI.lua_gc(_L, LuaGCOptions.LUA_GCSTEP, data) != 0;
            }
            finally
            {
                if (rawL != IntPtr.Zero)
                    LuaAPI.lua_settop(_L, top);
            }
        }

        void AdvanceCollector()
        {
            // One maintenance boundary, also when Lua GC is manually scheduled.
            translator.TrimIdentities();
            translator.SyncDiagnostics(rawL);
            if (!GcOnGrowth || stepping || gcStepRef == 0) return;
            int current = Memroy;
            int growth = current - gcAnchor;
            if (growth < 0) gcAnchor = current;
            if (growth < GrowthKiB) return;

            // A bounded work request, not a time limit. Only settle gcAnchor if
            // the collector was actually running; paused periods preserve growth
            // so the first Tick after RestartGc() performs the deferred work.
            int work = Math.Min(growth, MaxStepKiB / WorkPerKiB) * WorkPerKiB;
            int top = LuaAPI.lua_gettop(rawL);
            stepping = true;
            try
            {
                LuaAPI.lua_getref(rawL, gcStepRef);
                LuaAPI.xlua_pushinteger(rawL, work);
                // User __gc may call back into Tick or raise a Lua error.
                if (LuaAPI.lua_pcall(rawL, 1, 1, 0) != 0)
                    ThrowExceptionFromError(top);
                if (LuaAPI.lua_toboolean(rawL, -1))
                    gcAnchor = current;
            }
            finally
            {
                LuaAPI.lua_settop(rawL, top);
                stepping = false;
            }
        }
    }
}
