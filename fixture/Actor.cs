using System;
using UnityEngine;
using XLua;

namespace XZControl
{
    // Only the generated control registers business types for per-type wraps.
    public static class Bindings
    {
#if XZ_WRAP
        [LuaCallCSharp]
        public static Type[] Exports = { typeof(Actor), typeof(Vector3) };
#endif
        [CSharpCallLua]
        public static Type[] Callbacks = { typeof(Action), typeof(Func<int,int>) };
    }

    public sealed class Actor
    {
        public Vector3 Position { get; set; }
        public int Signatures, IntCalls, DoubleCalls, SetCalls, ThrowCalls, Removes;
        private Action listeners;
        public event Action Changed
        {
            add { listeners += value; }
            remove { ++Removes; listeners -= value; }
        }
        public int Count => listeners?.GetInvocationList().Length ?? 0;
        public void Clear() => listeners=null;
        public void Raise() => listeners?.Invoke();
        public int Add(int x, int y) { if (IntCalls<4) Signatures=Signatures*10+1; ++IntCalls; return x + y; }
        public double Add(double x, double y) { if (DoubleCalls<4) Signatures=Signatures*10+2; ++DoubleCalls; return x + y; }
        public Vector3 Shift(Vector3 v) => v + Vector3.one;
        public int Adjust(ref int x, out int y) { x += 2; y = x * 2; return 13; }
        public int Reject { set { ++SetCalls; throw new InvalidOperationException("reject-set"); } }
        public void Fail() { ++ThrowCalls; throw new InvalidOperationException("reject-call"); }
        public int Again(Func<int, int> fn) => fn(19) + 2;
    }
}
