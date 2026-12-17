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
        int gcAnchor, gcStepRef;
        bool stepping;

        // Keep one private function per state. Resolve the builtin before user
        // initialization. 'step' would otherwise also advance a stopped GC.
        static readonly byte[] StepChunk = System.Text.Encoding.ASCII.GetBytes(@"
local gc = collectgarbage
return function(kb)
    if gc and gc('isrunning') and not gc('step', 0) then gc('step', kb) end
end");

        void InitializePacing()
        {
            int top = LuaAPI.lua_gettop(rawL);
            if (LuaAPI.xluaL_loadbuffer(rawL, StepChunk, StepChunk.Length, "@XZLua/GcStep") != 0 ||
                LuaAPI.lua_pcall(rawL, 0, 1, 0) != 0)
                ThrowExceptionFromError(top);
            gcStepRef = LuaAPI.luaL_ref(rawL);
            gcAnchor = Memroy;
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

            // A bounded work request, not a time limit. Observe any shrinkage
            // on the next Tick. Idle frames never repay the same growth twice.
            gcAnchor = current;
            int work = Math.Min(growth, MaxStepKiB / WorkPerKiB) * WorkPerKiB;
            int top = LuaAPI.lua_gettop(rawL);
            stepping = true;
            try
            {
                LuaAPI.lua_getref(rawL, gcStepRef);
                LuaAPI.xlua_pushinteger(rawL, work);
                // User __gc may call back into Tick or raise a Lua error.
                if (LuaAPI.lua_pcall(rawL, 1, 0, 0) != 0)
                    ThrowExceptionFromError(top);
            }
            finally
            {
                LuaAPI.lua_settop(rawL, top);
                stepping = false;
            }
        }
    }
}
