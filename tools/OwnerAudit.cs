
// Only included in the owner audit. The delayed callback captures weak
// references, never the publishers or translators they identify.
namespace Lifetime
{
    internal static class OwnerAudit
    {
        static void Record(string stage, List<WeakReference> owners, List<WeakReference> plans)
        {
            var retained = new List<string>();
            string[] names = { "LuaEnv", "ObjectTranslator", "Counter" };
            for (int i = 0; i < owners.Count; ++i)
                if (owners[i].IsAlive)
                    retained.Add((i/3) + ":" + names[i%3]);
            Debug.Log($"XZOWNERS|{stage}|{Time.frameCount}|{plans.FindAll(p => p.IsAlive).Count}|{string.Join(",",retained)}");
        }

        internal static void Observe(List<WeakReference> owners, List<WeakReference> plans)
        {
            Record("inline",owners,plans);
            var context = System.Threading.SynchronizationContext.Current;
            void Measure(object state)
            {
                int step = (int)state;
                GC.Collect();
                GC.WaitForPendingFinalizers();
                GC.Collect();
                Record("post"+step,owners,plans);
                if (step == 1)
                    context.Post(Measure,2);
                else
                    Application.Quit();
            }
            context.Post(Measure,1);
        }
    }
}
