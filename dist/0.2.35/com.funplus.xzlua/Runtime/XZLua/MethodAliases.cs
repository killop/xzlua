using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.CompilerServices;
using Lua = XLua.LuaDLL.Lua;

namespace XLua
{
    public partial class ObjectTranslator
    {
        sealed class MemberIdentity : IEqualityComparer<MethodBase>
        {
            internal static readonly MemberIdentity Instance = new MemberIdentity();
            public bool Equals(MethodBase a, MethodBase b) => ReferenceEquals(a,b);
            public int GetHashCode(MethodBase m) => RuntimeHelpers.GetHashCode(m);
        }

        Dictionary<MethodBase,int> aliasSlots;
        int aliasCodecVersion;

        // tofunction and closed generics supply an exact member, not a group.
        // Each lookup still returns a fresh Lua closure. Only its environment's
        // fixed function slot is reused, never another closure's native cache.
        internal void PushMethodAlias(IntPtr state, MethodBase member)
        {
            if (aliasSlots == null)
            {
                aliasSlots = new Dictionary<MethodBase,int>(MemberIdentity.Instance);
                aliasCodecVersion = codecVersion;
            }
            else if (aliasCodecVersion != codecVersion)
            {
                aliasSlots.Clear();
                aliasCodecVersion = codecVersion;
            }
            if (aliasSlots.TryGetValue(member,out int slot))
            {
                PushSlot(state,slot);
                XZDiagnostics.AliasHit();
                return;
            }
            var method = methodWrapsCache._GenMethodWrap(member.DeclaringType,member.Name,new[] { member });
            slot = ReserveMethodSlot(state,method);
            aliasSlots[member] = slot;
        }

        void PushSlot(IntPtr state,int slot)
        {
#if USE_UNI_LUA || XZLUA_LEGACY_SLOTS
            Lua.xlua_pushinteger(state,slot);
            Lua.lua_pushstdcallcfunction(state,metaFunctions.FixCSFunctionWraper,1);
#else
            // xLua minimized wraps occupy non-negative ids.
            Lua.xlua_push_csharp_wrapper(state,~slot);
#endif
        }
    }

    public static partial class XZDiagnostics
    {
        public static long AliasHits;
        [System.Diagnostics.Conditional("XZLUA_TRACE")]
        internal static void AliasHit() { ++AliasHits; }
    }
}
