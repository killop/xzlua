using System;
using System.Runtime.InteropServices;
using UnityEngine;

namespace XZControl
{
    // Win64 Release IL2CPP. This is the same cumulative, process-wide
    // Boehm counter used by GC60. No Profiler or development build needed.
    internal static class BindingCounters
    {
#if !UNITY_EDITOR
        [DllImport("__Internal", CallingConvention = CallingConvention.Cdecl)]
        static extern void GC_get_heap_usage_safe(IntPtr heap, IntPtr free, IntPtr unmapped,
                                                   IntPtr since, out ulong total);

        static long Bytes()
        {
            GC_get_heap_usage_safe(IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, out ulong total);
            return checked((long)total);
        }

        static object sink;
        static void Control()
        {
            Bytes();
            long start = Bytes();
            long empty = Bytes() - start;
            start = Bytes();
            sink = new byte[1024];
            long positive = Bytes() - start;
            GC.KeepAlive(sink);
            Debug.Log($"XZCONTROL|{empty}|{positive}");
        }
#endif

        internal static void Sample(Action<string> run, string name, int expected, int steps)
        {
#if !UNITY_EDITOR
            if (name == "field") Control();
            // Match the length of the outer command, including a zero-trip
            // control. Do not charge setup or printing to a loop iteration.
            var counts = new[] { 0, steps, steps * 2 };
            var commands = Array.ConvertAll(counts, n => $"bench({n:D5},op,{expected})");
            foreach (var command in commands) run(command);
            var bytes = new long[5];
            var cycles = new int[5];
            for (int k = 0; k < commands.Length; ++k)
            {
                for (int r = 0; r < bytes.Length; ++r)
                {
                    run("collectgarbage('collect')");
                    int before = GC.CollectionCount(0);
                    long start = Bytes();
                    run(commands[k]);
                    bytes[r] = Bytes() - start;
                    cycles[r] = GC.CollectionCount(0) - before;
                }
                Debug.Log($"XZALLOC|{name}|{counts[k]}|{string.Join(",", bytes)}|{string.Join(",", cycles)}");
            }
            // Preserve the original workload's postcondition for both setters.
            // The 40k window must not change the next row's starting state.
            run(commands[1]);
#endif
        }
    }
}
