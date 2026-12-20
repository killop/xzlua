using System;
using System.Collections.Generic;
using System.Runtime.CompilerServices;

namespace XLua
{
    // Each page uses ZLua's ObjectSlotRegistry from the pinned upstream
    // source. xLua stores the view in the userdata metatable and uses a
    // stable signed index. A live slot can have a null object after release.
    public partial class ObjectPool
    {
        private sealed partial class ObjectSlotRegistry
        {
            internal const int PageSize = InitialCapacity;
            internal void Replace(uint id,object value) => _slots[id].Obj = value;
        }

        const int Size = ObjectSlotRegistry.PageSize;
        const int None = -1;

        sealed class Page
        {
            internal ObjectSlotRegistry Roots;
            internal WeakReference[] Publishers;
            internal int Next, Live;
        }

        Page[] pages = new Page[4];
        int pageCount, count;
        int available = None, spare = None;

        partial void NativeClear(ref bool handled);
        partial void NativeAdd(object obj, ref int result, ref bool handled);
        partial void NativeGet(int index, ref object result, ref bool handled);
        partial void NativeTryGet(int index, ref object obj, ref bool found, ref bool handled);
        partial void NativeReplace(int index, object obj, ref object old, ref bool handled);
        partial void NativeRemove(int index, ref object old, ref bool handled);
        partial void RetireNativeSlot(int index);

        public void Clear()
        {
            bool handled = false;
            NativeClear(ref handled);
            if (handled) return;
            for (int id = 0; id < pageCount; ++id)
            {
                var roots = pages[id]?.Roots;
                if (roots == null) continue;
                int baseIndex = id * Size;
                int limit = Math.Min(Size, count - baseIndex);
                for (int s = 0; s < limit; ++s)
                {
                    var slot = roots.Get((uint)s);
                    if (!ReferenceEquals(slot.ViewType, null) && !ReferenceEquals(slot.Obj, null))
                        RetireNativeSlot(baseIndex + s);
                }
            }
            Array.Clear(pages,0,pageCount);
            pageCount = count = 0;
            spare = available = None;
        }

        public int Add(object obj)
        {
            int result = -1;
            bool handled = false;
            NativeAdd(obj, ref result, ref handled);
            if (handled) return result;
            if (available == None)
            {
                if (pageCount == pages.Length) Array.Resize(ref pages,pages.Length * 2);
                pages[pageCount] = new Page { Next = None };
                available = pageCount++;
            }
            int id = available;
            var page = pages[id];
            if (page.Roots == null) page.Roots = new ObjectSlotRegistry();
            if (id == spare) spare = None;
            int slot = (int)page.Roots.Register(obj,typeof(object));
            if (++page.Live == Size) available = page.Next;
            int index = id * Size + slot;
            if (index >= count) count = index + 1;
            return index;
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        ObjectSlot Read(int index)
        {
            if ((uint)index >= (uint)count) return default;
            var roots = pages[index / Size].Roots;
            return roots == null ? default : roots.Get((uint)(index % Size));
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public object Get(int index)
        {
            object result = null;
            bool handled = false;
            NativeGet(index, ref result, ref handled);
            return handled ? result : Read(index).Obj;
        }

        [MethodImpl(MethodImplOptions.AggressiveInlining)]
        public bool TryGetValue(int index,out object obj)
        {
            obj = null;
            bool found = false, handled = false;
            NativeTryGet(index, ref obj, ref found, ref handled);
            if (handled) return found;
            var slot = Read(index);
            obj = slot.Obj;
            return !ReferenceEquals(slot.ViewType,null);
        }

        public object Replace(int index,object obj)
        {
            object old = null;
            bool handled = false;
            NativeReplace(index, obj, ref old, ref handled);
            if (handled) return old;
            if (!TryGetValue(index,out old)) return null;
            if (!ReferenceEquals(old, null) && !ReferenceEquals(old, obj)) RetireNativeSlot(index);
            var page = pages[index / Size];
            int slot = index % Size;
            page.Roots.Replace((uint)slot,obj);
            if (page.Publishers != null) page.Publishers[slot] = null;
            return old;
        }

        public object Remove(int index)
        {
            object old = null;
            bool handled = false;
            NativeRemove(index, ref old, ref handled);
            if (handled) return old;
            if (!TryGetValue(index,out old)) return null;
            if (!ReferenceEquals(old, null)) RetireNativeSlot(index);
            int id = index / Size;
            var page = pages[id];
            int slot = index % Size;
            page.Roots.Unregister((uint)slot);
            if (page.Publishers != null) page.Publishers[slot] = null;
            if (page.Live-- == Size)
            {
                page.Next = available;
                available = id;
            }
            if (page.Live == 0)
            {
                // A single spare avoids repeatedly allocating at a page boundary.
                if (spare == None) spare = id;
                else
                {
                    page.Roots = null;
                    page.Publishers = null;
                }
            }
            return old;
        }
    }

    public partial class ObjectTranslator
    {
        // One environment owns the loader state, Lua reference and optional
        // native layout for a type. They become available independently.
        // Reserve the loader before calling user code and merge later writes
        // with the current entry, including those produced by reentry.
        internal enum LoadStatus : byte
        {
            Unloaded = 0,
            Loading = 1,
            Ready = 2,
        }

        sealed class Registration
        {
            internal int Id;
            internal LoadStatus Status;
            internal int OwnerDepth;
            internal bool Adopting;
            internal IntPtr Layout;
            internal IntPtr Record;
            internal bool RecordChecked;
        }
        struct LoadJournalEntry
        {
            internal Type Type;
            internal int Id;
            internal Type Canonical;
        }
        struct PushJournalEntry
        {
            internal object Obj;
            internal int Index;
            internal Type Canonical;
        }
        Dictionary<Type,Registration> registrations = new Dictionary<Type,Registration>();
        int registrationDepth;
        List<LoadJournalEntry> registrationJournal;
        List<PushJournalEntry> pushJournal;

        int BeginLoadTransaction(out int pushMark)
        {
            ++registrationDepth;
            pushMark = pushJournal == null ? 0 : pushJournal.Count;
            return registrationJournal == null ? 0 : registrationJournal.Count;
        }

        void JournalCachedPush(object obj, int index, Type type)
        {
            if (registrationDepth <= 0 || obj == null || type == null) return;
            if (type.IsArray || typeof(MulticastDelegate).IsAssignableFrom(type)) return;
            Type canonical = aliasCfg.TryGetValue(type, out var alias) ? alias : type;
            if (!registrations.TryGetValue(canonical, out var canonicalRow) || canonicalRow.Status != LoadStatus.Loading)
                return;
            if (pushJournal == null) pushJournal = new List<PushJournalEntry>();
            pushJournal.Add(new PushJournalEntry { Obj = obj, Index = index, Canonical = canonical });
        }

        void CommitLoadTransaction()
        {
            if (registrationDepth > 0 && --registrationDepth == 0)
            {
                registrationJournal?.Clear();
                pushJournal?.Clear();
            }
        }

        void RollbackLoadTransaction(IntPtr L, int mark, int pushMark)
        {
            if (pushJournal != null)
            {
                for (int i = pushJournal.Count - 1; i >= pushMark; --i)
                {
                    var entry = pushJournal[i];
                    if (registrations.TryGetValue(entry.Canonical, out var canonicalRow))
                    {
                        if (canonicalRow.Status == LoadStatus.Ready)
                        {
                            pushJournal.RemoveAt(i);
                            continue;
                        }
                        if (canonicalRow.Status == LoadStatus.Loading &&
                            canonicalRow.OwnerDepth > 0 && canonicalRow.OwnerDepth < registrationDepth)
                        {
                            // Belongs to an outer still-loading registration; retain in journal so
                            // outer failure still rolls it back while outer success preserves it.
                            continue;
                        }
                    }
                    // Clear reverse mapping and weak cache slot so retrying Push re-enters
                    // getTypeId/delay loader with a complete metatable (leaving any already-held
                    // Lua userdata safely backed by its pool slot until GC collects it).
                    ClearCachedObjectMapping(entry.Obj, entry.Index);
                    if (L != IntPtr.Zero && cacheRef != LuaIndexes.LUA_REGISTRYINDEX && cacheRef > 0)
                    {
                        int savedTop = LuaDLL.Lua.lua_gettop(L);
                        LuaDLL.Lua.xlua_rawgeti(L, LuaIndexes.LUA_REGISTRYINDEX, cacheRef);
                        if (LuaDLL.Lua.lua_istable(L, -1))
                        {
                            LuaDLL.Lua.lua_pushnil(L);
                            LuaDLL.Lua.xlua_rawseti(L, -2, entry.Index);
                        }
                        LuaDLL.Lua.lua_settop(L, savedTop);
                    }
                    pushJournal.RemoveAt(i);
                }
            }
            if (registrationJournal != null)
            {
                for (int i = registrationJournal.Count - 1; i >= mark; --i)
                {
                    var entry = registrationJournal[i];
                    // Preserve independent registrations that already completed cleanly
                    // (e.g. PushDecimal inside a failing outer delay loader) or belong to an
                    // outer still-loading registration.
                    if (registrations.TryGetValue(entry.Canonical, out var canonicalRow))
                    {
                        if (canonicalRow.Status == LoadStatus.Ready)
                        {
                            registrationJournal.RemoveAt(i);
                            continue;
                        }
                        if (canonicalRow.Status == LoadStatus.Loading &&
                            canonicalRow.OwnerDepth > 0 && canonicalRow.OwnerDepth < registrationDepth)
                        {
                            continue;
                        }
                    }
                    if (registrations.TryGetValue(entry.Type, out var r) && r.Id == entry.Id)
                    {
                        r.Id = 0;
                        r.Status = LoadStatus.Unloaded;
                        r.OwnerDepth = 0;
                        typeMap.Remove(entry.Id);
                        if (decimal_type_id == entry.Id || entry.Type == typeof(decimal))
                            decimal_type_id = -1;
                        if (L != IntPtr.Zero && entry.Id > 0)
                            LuaDLL.Lua.luaL_unref(L, LuaIndexes.LUA_REGISTRYINDEX, entry.Id);
                    }
                    registrationJournal.RemoveAt(i);
                }
            }
            if (registrationDepth > 0) --registrationDepth;
        }

        Registration GetOrAddRegistration(Type type)
        {
            if (!registrations.TryGetValue(type,out var row))
                registrations[type] = row = new Registration();
            return row;
        }

        bool BeginRegistration(Type type)
        {
            var row = GetOrAddRegistration(type);
            if (row.Status != LoadStatus.Unloaded) return false;
            row.Status = LoadStatus.Loading;
            row.OwnerDepth = registrationDepth + 1;
            return true;
        }

        void CompleteRegistration(Type type)
        {
            var row = GetOrAddRegistration(type);
            row.Status = LoadStatus.Ready;
            row.OwnerDepth = 0;
        }

        void AbortRegistration(IntPtr L, Type type, string typeKey, bool createdMeta, int prevId)
        {
            if (registrations.TryGetValue(type, out var row))
            {
                row.Status = LoadStatus.Unloaded;
                row.OwnerDepth = 0;
                if (prevId == 0 && row.Id != 0)
                {
                    typeMap.Remove(row.Id);
                    row.Id = 0;
                }
            }
            if (createdMeta && L != IntPtr.Zero && !string.IsNullOrEmpty(typeKey))
            {
                LuaDLL.Lua.xlua_pushasciistring(L, typeKey);
                LuaDLL.Lua.lua_pushnil(L);
                LuaDLL.Lua.lua_rawset(L, LuaIndexes.LUA_REGISTRYINDEX);
            }
        }

        bool TryTypeId(Type type,out int id)
        {
            if (registrations.TryGetValue(type,out var row) && row.Id != 0)
            {
                id = row.Id;
                return true;
            }
            id = 0;
            return false;
        }

        void SetTypeId(Type type,int id)
        {
            var row = GetOrAddRegistration(type);
            if (row.Id != 0 || id <= 0) throw new InvalidOperationException("Invalid Lua type registration");
            row.Id = id;
            if (registrationDepth > 0)
            {
                Type canonical = aliasCfg.TryGetValue(type, out var alias) ? alias : type;
                if (!(registrations.TryGetValue(canonical, out var canonicalRow) && canonicalRow.Status == LoadStatus.Ready))
                {
                    if (registrationJournal == null) registrationJournal = new List<LoadJournalEntry>();
                    registrationJournal.Add(new LoadJournalEntry { Type = type, Id = id, Canonical = canonical });
                }
            }
        }

        int identityPeak;

        partial void TrimNativeIdentities(ref bool handled);
        partial void ShutdownNativeStorage();
        partial void SyncNativeTrace(IntPtr state);

        // Never replace the map during a userdata finalizer. At a collection
        // boundary use the original comparer and preserve every live slot id.
        internal void TrimIdentities()
        {
            bool handled = false;
            TrimNativeIdentities(ref handled);
            if (handled) return;
            int live = reverseMap.Count;
            if (identityPeak < 4096 || live > identityPeak / 4) return;
            var compact = new Dictionary<object,int>(live,reverseMap.Comparer);
            foreach (var pair in reverseMap) compact.Add(pair.Key,pair.Value);
            reverseMap = compact;
            identityPeak = live;
        }

        internal void SyncDiagnostics(IntPtr state) => SyncNativeTrace(state);
    }
}
