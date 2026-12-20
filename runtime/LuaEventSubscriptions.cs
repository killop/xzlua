// Derived from Code Philosophy ZXLua, MIT. See ZLua-License.txt.
using System;
using System.Collections.Generic;
using System.Reflection;
using LuaAPI = XLua.LuaDLL.Lua;

namespace XLua
{
    /// <summary>Optional snapshot for events stored outside the publisher's delegate fields.</summary>
    public interface ILuaEventSource
    {
        /// <summary>Return the current stored delegate, including null for an empty event.
        /// Return false for unknown events. Implementations must have no side effects.</summary>
        bool TryGetEventListeners(string eventName, out Delegate listeners);
    }

    // Only subscriptions made through a Lua event accessor belong to the
    // domain. Neither the publisher nor the delegate is rooted by this list.
    internal sealed class LuaEventSubscriptions
    {
        // The CLR reports success even for a missing chain. Keep evidence local
        // to this invocation so a throw or nested event cannot publish it.
        internal sealed class Removal
        {
            private sealed class FieldExpectation
            {
                internal readonly FieldInfo Field;
                internal readonly Delegate Expected;
                internal FieldExpectation(FieldInfo field, Delegate expected) { Field = field; Expected = expected; }
            }

            private readonly List<FieldExpectation> _expected = new List<FieldExpectation>();

            internal readonly Delegate[] Parts;
            internal bool HasRelatedListeners { get; private set; }
            private Delegate _exact;
            private bool _ambiguous;

            internal Removal(object owner, Type declaringType, Delegate handler, Delegate[] parts)
            {
                Parts = parts;
                var flags = BindingFlags.DeclaredOnly | BindingFlags.Public | BindingFlags.NonPublic |
                    (owner == null ? BindingFlags.Static : BindingFlags.Instance);
                // An override can forward to a private field on a base class.
                for (var type = owner?.GetType() ?? declaringType; type != null; type = type.BaseType)
                {
                    foreach (var field in type.GetFields(flags))
                    {
                        if (field.FieldType != handler.GetType() ||
                            !(field.GetValue(owner) is Delegate before)) continue;
                        var expected = Delegate.Remove(before, handler);
                        if (!ReferenceEquals(expected, before))
                        {
                            HasRelatedListeners = true;
                            _expected.Add(new FieldExpectation(field, expected));
                            if (expected != null && expected.GetInvocationList().Length == 0 &&
                                SameListeners(before, handler))
                            {
                                _ambiguous |= _exact != null && !ReferenceEquals(_exact, before);
                                _exact = before;
                            }
                        }
                        else if (!HasRelatedListeners)
                        {
                            // The host may have split a single batch since +=.
                            // A surviving part rules out guessing from the batch.
                            foreach (var item in before.GetInvocationList())
                                if (Array.IndexOf(parts, item) >= 0) { HasRelatedListeners = true; break; }
                        }
                    }
                    if (owner == null) break;
                }
            }

            // Removing an equal but distinct chain can leave a non-null,
            // uncallable empty wrapper on Mono. Use the stored chain when
            // the entire list matches, never a suffix or an arbitrary field.
            internal Delegate Argument(Delegate handler, Delegate reported, bool supplied)
            {
                if (supplied) return SameListeners(reported, handler) ? reported : handler;
                return _ambiguous || _exact == null ? handler : _exact;
            }

            // Mono can represent an empty list as a non-null delegate whose
            // Equals throws. Compare the invocations, including null vs empty.
            private static bool SameListeners(Delegate left, Delegate right)
            {
                if (ReferenceEquals(left, right)) return true;
                var a = left?.GetInvocationList() ?? Array.Empty<Delegate>();
                var b = right?.GetInvocationList() ?? Array.Empty<Delegate>();
                if (a.Length != b.Length) return false;
                for (int i = 0; i < a.Length; ++i)
                    if (!a[i].Equals(b[i])) return false;
                return true;
            }

            internal bool TryRead(object owner, out Delegate chain, out FieldInfo field)
            {
                chain = null;
                field = null;
                try
                {
                    foreach (var candidate in _expected)
                    {
                        var current = (Delegate)candidate.Field.GetValue(owner);
                        if (!SameListeners(current, candidate.Expected)) continue;
                        // Never select a field just because its type or name matches.
                        if (field != null && !SameListeners(chain, current)) return false;
                        chain = current;
                        field = candidate.Field;
                    }
                    return field != null;
                }
                catch (Exception) { return false; }
            }
        }

        internal struct PendingAdd
        {
            internal Entry Entry;
            internal long Generation;
            internal object Batch;
            internal object Owner;
            internal EventPlan Remove;
            internal Delegate Handler;
            internal WeakReference Publisher;
            internal WeakReference Listener;
            internal bool HadBefore;
            internal int BeforeCount;
            internal Delegate[] Parts;
            internal Entry[] BatchEntries;
            internal long[] BatchGenerations;
            internal bool[] BatchHadBefore;
            internal int[] BatchBeforeCounts;
        }

        internal PendingAdd BeginAdd(object owner, EventPlan remove, Delegate handler, bool mayBeMulticast,
            WeakReference publisher = null, WeakReference listener = null)
        {
            if (handler == null || remove.DeclaringType == null)
                return default;
            Delegate[] parts = mayBeMulticast ? handler.GetInvocationList() : null;
            if (parts != null && parts.Length > 1)
            {
                var batch = new object();
                var entries = new Entry[parts.Length];
                var gens = new long[parts.Length];
                var hadBefore = new bool[parts.Length];
                var beforeCounts = new int[parts.Length];
                for (int i = 0; i < parts.Length; ++i)
                {
                    Delegate part = parts[i];
                    hadBefore[i] = Entry.TryProbeCount(owner, remove, part, out beforeCounts[i], out _, out _);
                    var e = Append(owner, remove, part, batch, allowMerge: false);
                    entries[i] = e;
                    gens[i] = e.Generation;
                }
                return new PendingAdd
                {
                    Batch = batch,
                    Owner = owner,
                    Remove = remove,
                    Parts = parts,
                    BatchEntries = entries,
                    BatchGenerations = gens,
                    BatchHadBefore = hadBefore,
                    BatchBeforeCounts = beforeCounts,
                };
            }
            bool hadBeforeSingle = Entry.TryProbeCount(owner, remove, handler, out int beforeCount, out _, out _);
            var entry = Append(owner, remove, handler, null, publisher, listener, allowMerge: false);
            return new PendingAdd
            {
                Entry = entry,
                Generation = entry.Generation,
                Owner = owner,
                Remove = remove,
                Handler = handler,
                Publisher = publisher,
                Listener = listener,
                HadBefore = hadBeforeSingle,
                BeforeCount = beforeCount,
            };
        }

        internal void CommitAdd(in PendingAdd pending)
        {
            if (pending.BatchEntries != null)
            {
                bool anyCancelled = false;
                for (int i = 0; i < pending.BatchEntries.Length; ++i)
                {
                    if (pending.BatchEntries[i].Generation != pending.BatchGenerations[i])
                    {
                        anyCancelled = true;
                        break;
                    }
                }
                if (!anyCancelled || pending.Remove == null || pending.Parts == null) return;
                var restoredBatch = new object();
                for (int i = 0; i < pending.Parts.Length; ++i)
                {
                    Delegate part = pending.Parts[i];
                    if (part == null || !pending.BatchHadBefore[i]) continue;
                    // Handle each distinct delegate once (preserving duplicate multiplicities).
                    bool seenEarlier = false;
                    for (int k = 0; k < i; ++k)
                    {
                        if (ReferenceEquals(pending.Parts[k], part) || (pending.Parts[k] != null && pending.Parts[k].Equals(part)))
                        {
                            seenEarlier = true;
                            break;
                        }
                    }
                    if (seenEarlier) continue;
                    int partOcc = 0;
                    int survivingTracked = 0;
                    for (int k = i; k < pending.Parts.Length; ++k)
                    {
                        var pk = pending.Parts[k];
                        if (ReferenceEquals(pk, part) || (pk != null && pk.Equals(part)))
                        {
                            ++partOcc;
                            if (pending.BatchEntries[k].Generation == pending.BatchGenerations[k])
                                ++survivingTracked;
                        }
                    }
                    if (!Entry.TryProbeCount(pending.Owner, pending.Remove, part, out int afterCount, out _, out _))
                        continue;
                    int netAdded = afterCount - pending.BatchBeforeCounts[i];
                    int expectedSurviving = Math.Min(partOcc, Math.Max(0, netAdded));
                    for (int r = survivingTracked; r < expectedSurviving; ++r)
                        Append(pending.Owner, pending.Remove, part, restoredBatch, allowMerge: false);
                }
                return;
            }
            if (pending.Entry == null) return;
            if (pending.Entry.Generation != pending.Generation)
            {
                // A reentrant remove inside add cancelled the pending entry.
                // If add notified BEFORE attaching (so the inner remove ran on an empty chain
                // and add subsequently attached the handler), restore the surviving subscription.
                if (pending.HadBefore && pending.Remove != null && pending.Handler != null &&
                    Entry.TryProbeCount(pending.Owner, pending.Remove, pending.Handler, out int afterCount, out _, out _) &&
                    afterCount > pending.BeforeCount)
                {
                    Append(pending.Owner, pending.Remove, pending.Handler, null, pending.Publisher, pending.Listener, allowMerge: true);
                }
                return;
            }
            if (activeCount < 2) return;
            var last = Entries[activeCount - 1];
            if (!ReferenceEquals(last, pending.Entry) || last.Count != 1 || last.Batch != null) return;
            var prev = Entries[activeCount - 2];
            if (prev.Batch == null && prev.CanMergeWith(last))
            {
                ++prev.Count;
                RemoveEntries(activeCount - 1);
            }
        }

        internal void AbortAdd(in PendingAdd pending)
        {
            if (pending.Batch != null)
            {
                for (int i = activeCount - 1; i >= 0; --i)
                {
                    if (ReferenceEquals(Entries[i].Batch, pending.Batch))
                        RemoveEntries(i, Entries[i].Count);
                }
                return;
            }
            if (pending.Entry == null || pending.Entry.Generation != pending.Generation) return;
            for (int i = activeCount - 1; i >= 0; --i)
            {
                if (ReferenceEquals(Entries[i], pending.Entry))
                {
                    RemoveEntries(i, 1);
                    break;
                }
            }
        }
        internal struct RemovalScope
        {
            internal Removal Multicast;
            internal long CutoffGeneration;
        }

#if ENABLE_IL2CPP
        [UnityEngine.Scripting.Preserve]
#endif
        internal RemovalScope PrepareRemoval(object owner, EventPlan remove,
            ref Delegate argument, bool mayBeMulticast)
        {
            var scope = new RemovalScope { CutoffGeneration = nextGeneration };
            if (argument == null) return scope;
            var parts = mayBeMulticast ? argument.GetInvocationList() : null;
            if (parts == null || parts.Length < 2)
            {
                if (!hasSingletons) return scope;
                bool any = false;
                for (int i = activeCount - 1; i >= 0; --i)
                {
                    var entry = Entries[i];
                    if (!entry.Singleton) continue;
                    any = true;
                    if (!entry.SameEvent(owner, remove) || !entry.Matches(argument)) continue;
                    argument = entry.RemovalArgument(owner, argument);
                    break;
                }
                if (!any) hasSingletons = false;
                return scope;
            }
            try
            {
                var removal = new Removal(owner, remove.DeclaringType, argument, parts);
                bool supplied = remove.TryReadSource(owner, argument.GetType(), out var reported);
                argument = removal.Argument(argument, reported, supplied);
                scope.Multicast = removal;
                return scope;
            }
            catch (Exception)
            {
                // Missing metadata cannot prevent the actual accessor call.
                return scope;
            }
        }

        internal sealed class Entry
        {
            private WeakReference _owner;
            private WeakReference _handler;
            private bool shared;
            private readonly EventPlan _remove;
            internal int Count = 1;
            internal long Generation;
            // A token, never a delegate or publisher. Only multicast adds need one.
            internal object Batch;
            internal bool Singleton;
            internal FieldInfo SingletonField;
            internal bool IndeterminateRetry;

            // Unity Mono can leave a one-element multicast wrapper. Its inner
            // delegate fails to unsubscribe. Pass the exact wrapper only while
            // it still represents this single listener, even after host edits.
            internal Delegate RemovalArgument(object owner, Delegate handler)
            {
                if (!Singleton) return handler;
                try
                {
                    Delegate chain;
                    if (SingletonField != null) chain = (Delegate)SingletonField.GetValue(owner);
                    else if (!_remove.TryReadSource(owner, handler.GetType(), out chain)) return handler;
                    if (chain == null || ReferenceEquals(chain, handler)) return handler;
                    var parts = chain.GetInvocationList();
                    if (parts.Length == 1 && handler.Equals(parts[0])) return chain;
                }
                catch (Exception) { }
                return handler;
            }

            internal Entry(object owner, EventPlan remove, Delegate handler, object batch, WeakReference publisher, WeakReference listener, long generation)
            {
                Batch = batch;
                Generation = generation;
                SetTargets(owner,handler,publisher,listener);
                _remove = remove;
            }

            // Pooled publisher and bridge tokens are immutable weak handles.
            // A miss (including a different slot for the same object) still
            // uses normal reference/delegate equality and ordering.
            internal bool Identifies(EventPlan remove, WeakReference publisher, WeakReference listener) =>
                shared && listener == _handler && publisher == _owner && _remove.Matches(remove);

            void SetTargets(object owner, Delegate handler, WeakReference publisher, WeakReference listener)
            {
                if (listener != null && (owner == null || publisher != null))
                {
                    _owner = publisher;
                    _handler = listener;
                    shared = true;
                }
                else if (shared || _handler == null)
                {
                    _owner = owner == null ? null : new WeakReference(owner);
                    _handler = new WeakReference(handler);
                    shared = false;
                }
                else
                {
                    if (_owner != null && !ReferenceEquals(_owner.Target, owner)) _owner.Target = owner;
                    if (!IsSame(handler)) _handler.Target = handler;
                }
            }

            internal bool Dead => !_handler.IsAlive || (_owner != null && !_owner.IsAlive);


            internal bool SameEvent(object owner, EventPlan remove) =>
                _remove.Matches(remove) &&
                (_owner == null ? owner == null : ReferenceEquals(owner, _owner.Target));

            // Only detached entries may be retargeted. Preserve the weak handles
            // even when different publishers or callbacks alternate at this event.
            internal bool TryReuse(object owner, EventPlan remove, Delegate handler, WeakReference publisher, WeakReference listener, long generation)
            {
                if (!_remove.Matches(remove) ||
                    (_owner == null) != (owner == null))
                    return false;
                if (!Identifies(remove,publisher,listener)) SetTargets(owner,handler,publisher,listener);
                IndeterminateRetry = false;
                Singleton = false;
                SingletonField = null;
                Count = 1;
                Generation = generation;
                return true;
            }

            internal Delegate Handler => (Delegate)_handler.Target;
            internal bool IsSame(Delegate handler) => ReferenceEquals(handler, _handler.Target);
            internal bool Matches(Delegate handler)
            {
                object target = _handler.Target;
                return ReferenceEquals(handler, target) || handler.Equals(target);
            }

            internal bool CanMergeWith(Entry other)
            {
                if (other == null) return false;
                if (shared && other.shared && ReferenceEquals(_owner, other._owner) &&
                    ReferenceEquals(_handler, other._handler) && _remove.Matches(other._remove))
                    return true;
                object owner = _owner?.Target;
                object otherOwner = other._owner?.Target;
                if ((_owner == null) != (other._owner == null) || !ReferenceEquals(owner, otherOwner)) return false;
                var h = (Delegate)_handler.Target;
                var oh = (Delegate)other._handler.Target;
                return h != null && ReferenceEquals(h, oh) && _remove.Matches(other._remove);
            }

            internal enum DetachOutcome : byte
            {
                Detached = 0,
                RetainForRetry = 1,
                Indeterminate = 2,
            }

            static int InvocationCount(Delegate chain, Delegate needle)
            {
                if (chain == null) return 0;
                var list = chain.GetInvocationList();
                int total = 0;
                for (int i = 0; i < list.Length; ++i)
                {
                    if (ReferenceEquals(list[i], needle) || list[i].Equals(needle))
                        ++total;
                }
                return total;
            }

            internal static bool TryProbeCount(object owner, EventPlan remove, Delegate handler,
                out int count, out bool exact, out int maxSingleField)
            {
                count = 0;
                exact = false;
                maxSingleField = 0;
                Type decl = remove.DeclaringType;
                if (decl == null || handler == null) return false;
                Type handlerType = handler.GetType();
                if (remove.TryReadSource(owner, handlerType, out var sourceChain))
                {
                    count = maxSingleField = InvocationCount(sourceChain, handler);
                    exact = true;
                    return true;
                }
                bool isStatic = owner == null;
                Type effectiveDecl = remove.EffectiveDeclaringType(owner) ?? decl;
                var flags = BindingFlags.DeclaredOnly | BindingFlags.Public | BindingFlags.NonPublic |
                            (isStatic ? BindingFlags.Static : BindingFlags.Instance);
                string eventName = remove.EventName;
                string backingName = eventName != null ? "<" + eventName + ">k__BackingField" : null;
                bool hasExactNamed = false;
                int exactNamedCount = 0;
                int compatibleFields = 0;
                Type singleCompatibleDecl = null;
                int sum = 0;
                int maxField = 0;
                for (Type cur = isStatic ? decl : owner.GetType(); cur != null && cur != typeof(object); cur = cur.BaseType)
                {
                    var fields = cur.GetFields(flags);
                    for (int i = 0; i < fields.Length; ++i)
                    {
                        var f = fields[i];
                        if (!typeof(Delegate).IsAssignableFrom(f.FieldType)) continue;
                        if (f.FieldType != handlerType && !f.FieldType.IsAssignableFrom(handlerType) && !handlerType.IsAssignableFrom(f.FieldType))
                            continue;
                        ++compatibleFields;
                        singleCompatibleDecl = cur;
                        object val = f.GetValue(isStatic ? null : owner);
                        int c = val is Delegate del ? InvocationCount(del, handler) : 0;
                        sum += c;
                        if (c > maxField) maxField = c;
                        if (!hasExactNamed && cur == effectiveDecl && eventName != null &&
                            (string.Equals(f.Name, eventName, StringComparison.Ordinal) ||
                             string.Equals(f.Name, backingName, StringComparison.Ordinal)))
                        {
                            hasExactNamed = true;
                            exactNamedCount = c;
                        }
                    }
                    if (isStatic) break;
                }
                if (compatibleFields == 0) return false;
                if (hasExactNamed)
                {
                    count = maxSingleField = exactNamedCount;
                    exact = true;
                    return true;
                }
                count = sum;
                maxSingleField = maxField;
                exact = compatibleFields == 1 && singleCompatibleDecl == effectiveDecl;
                return true;
            }

            internal DetachOutcome Detach(out Exception error)
            {
                error = null;
                object owner = _owner?.Target;
                var handler = (Delegate)_handler.Target;
                if ((_owner != null && owner == null) || handler == null)
                    return DetachOutcome.Detached;
                // CLR handlers delimit sequences for Delegate.Remove but stay
                // subscribed when the domain goes away.
                if (!(handler.Target is DelegateBridgeBase))
                    return DetachOutcome.Detached;

                var argument = RemovalArgument(owner,handler);
                while (Count > 0)
                {
                    bool hadBefore = TryProbeCount(owner, _remove, handler, out int beforeCount, out bool beforeExact, out _);
                    try
                    {
                        _remove.Remove(owner, argument);
                        --Count;
                    }
                    catch (Exception ex)
                    {
                        error = ex;
                        bool hasAfter = TryProbeCount(owner, _remove, handler, out int afterCount, out bool afterExact, out int afterMaxField);
                        UnityEngine.Debug.LogException(ex);
                        if (hasAfter)
                        {
                            if (afterCount == 0 && (afterExact || (hadBefore && beforeCount > 0)))
                            {
                                Count = 0;
                                return DetachOutcome.Detached;
                            }
                            if (hadBefore && beforeCount > afterCount)
                            {
                                if (beforeExact && afterExact)
                                    Count = Math.Max(0, Count - (beforeCount - afterCount));
                                else
                                    Count = Math.Max(afterMaxField, Math.Max(0, Count - 1));
                                if (Count == 0)
                                    return DetachOutcome.Detached;
                            }
                            return DetachOutcome.RetainForRetry;
                        }
                        return DetachOutcome.Indeterminate;
                    }
                }
                return DetachOutcome.Detached;
            }
        }

        private const int MaxSpares = 16;
        private readonly List<Entry> Entries = new List<Entry>();
        // Active subscriptions occupy an ordered prefix. A bounded suffix
        // reuses weak handles. Balanced +/- pairs only move the boundary.
        private int activeCount;
        private int untilSweep = 256;
        private bool hasSingletons;
        private long nextGeneration;

        // Called only after a successful accessor, including native fast paths.
#if ENABLE_IL2CPP
        [UnityEngine.Scripting.Preserve]
#endif
        internal void Record(object owner, EventPlan remove,
            Delegate handler, bool add, bool mayBeMulticast, RemovalScope scope,
            WeakReference publisher, WeakReference listener)
        {
            if (handler == null || remove.DeclaringType == null)
                return;

            Removal removal = scope.Multicast;
            Delegate[] parts = removal?.Parts ?? (mayBeMulticast ? handler.GetInvocationList() : null);
            if (parts != null && parts.Length > 1)
            {
                if (add)
                {
                    var batch = new object();
                    foreach (Delegate part in parts)
                        Append(owner, remove, part, batch);
                }
                else
                    RemoveSequence(owner, remove, parts, removal, scope.CutoffGeneration);
                return;
            }

            if (add)
                Append(owner, remove, handler, null, publisher, listener);
            else
            {
                long cutoff = scope.CutoffGeneration;
                for (int i = activeCount - 1; i >= 0; --i)
                {
                    Entry entry = Entries[i];
                    if (entry.Generation > cutoff) continue;
                    if (!entry.Identifies(remove,publisher,listener) &&
                        (!entry.SameEvent(owner, remove) || !entry.Matches(handler))) continue;
                    RemoveEntries(i);
                    break;
                }
            }
        }

        private void RemoveEntries(int index, int count = 1)
        {
            Entry entry = Entries[index];
            entry.Count -= count;
            if (entry.Count != 0) return;
            entry.Generation = 0;
            if (index != --activeCount)
            {
                Entries.RemoveAt(index);
                Entries.Add(entry);
            }
            if (Entries.Count - activeCount > MaxSpares)
                Entries.RemoveAt(Entries.Count - 1);
        }

        private void DropSpares()
        {
            if (activeCount < Entries.Count)
                Entries.RemoveRange(activeCount, Entries.Count - activeCount);
        }

        // A void remove accessor also succeeds when the requested chain was
        // absent. Reconcile multiplicities with the real, post-remove chain.
        private void RemoveSequence(object owner, EventPlan remove, Delegate[] parts, Removal removal, long cutoff)
        {
            FieldInfo field = null;
            if (remove.TryReadSource(owner, parts[0].GetType(), out var chain) ||
                (removal != null && removal.TryRead(owner, out chain, out field)))
            {
                var listeners = chain?.GetInvocationList() ?? Array.Empty<Delegate>();
                var remaining = new Dictionary<Delegate, int>();
                foreach (var handler in listeners)
                {
                    remaining.TryGetValue(handler, out int count);
                    remaining[handler] = count + 1;
                }
                for (int i = 0; i < activeCount; ++i)
                {
                    var entry = Entries[i];
                    if (!entry.SameEvent(owner, remove) || !(entry.Handler is Delegate handler)) continue;
                    remaining.TryGetValue(handler, out int count);

                    // Preserve the first occurrences. Delegate.Remove removes the last.
                    int keep = Math.Min(count, entry.Count);
                    remaining[handler] = count - keep;
                    entry.Singleton = keep == 1 && listeners.Length == 1 && !ReferenceEquals(chain, listeners[0]);
                    entry.SingletonField = entry.Singleton ? field : null;
                    hasSingletons |= entry.Singleton;
                    if (keep != entry.Count) RemoveEntries(i, entry.Count - keep);
                    if (keep == 0) --i;
                }
                return;
            }

            if (removal?.HasRelatedListeners == true) return;

            // An opaque accessor cannot certify adjacency across separate adds.
            // Retain weak cleanup records for uncertain removals until retirement.
            var indices = new List<int>();
            for (int i = 0; i < activeCount; ++i)
            {
                Entry entry = Entries[i];
                if (entry.Generation > cutoff) continue;
                if (entry.SameEvent(owner, remove))
                    for (int j = 0; j < entry.Count; ++j)
                        indices.Add(i);
            }
            for (int start = indices.Count - parts.Length; start >= 0; --start)
            {
                object batch = Entries[indices[start]].Batch;
                if (batch == null) continue;
                int j = 0;
                while (j < parts.Length && Entries[indices[start + j]].Batch == batch &&
                    Entries[indices[start + j]].Matches(parts[j]))
                    ++j;
                if (j != parts.Length)
                    continue;
                while (j > 0)
                    RemoveEntries(indices[start + --j]);
                return;
            }
        }

        private Entry Append(object owner, EventPlan remove, Delegate handler, object batch,
            WeakReference publisher = null, WeakReference listener = null, bool allowMerge = true)
        {
            // Compress only identical objects. Equal delegates can die separately.
            Entry last = activeCount > 0 ? Entries[activeCount - 1] : null;
            if (allowMerge && last != null && last.Batch == batch &&
                (last.Identifies(remove,publisher,listener) || last.SameEvent(owner, remove) && last.IsSame(handler)))
            {
                ++last.Count;
                return last;
            }
            if (activeCount != 0 && --untilSweep == 0)
            {
                DropSpares();
                Entries.RemoveAll(entry => entry.Dead);
                activeCount = Entries.Count;
                untilSweep = Math.Max(256, activeCount);
            }

            long gen = ++nextGeneration;
            for (int i = activeCount; i < Entries.Count; ++i)
            {
                Entry spare = Entries[i];
                if (!spare.TryReuse(owner, remove, handler, publisher, listener, gen)) continue;
                spare.Batch = batch;
                if (i != activeCount)
                {
                    Entries[i] = Entries[activeCount];
                    Entries[activeCount] = spare;
                }
                ++activeCount;
                return spare;
            }
            var created = new Entry(owner, remove, handler, batch, publisher, listener, gen);
            Entries.Insert(activeCount, created);
            ++activeCount;
            return created;
        }

        internal bool TracksBridge(object bridge)
        {
            if (bridge == null) return false;
            for (int i = 0; i < activeCount; ++i)
            {
                var h = Entries[i].Handler;
                if (h != null && ReferenceEquals(h.Target, bridge))
                    return true;
            }
            return false;
        }

        internal bool Closing { get; private set; }

        internal void DetachAll(bool retryIndeterminate = true)
        {
            if (Closing) throw new InvalidOperationException("Recursive event shutdown");
            Closing = true;
            List<Entry> retained = null;
            List<Exception> indeterminate = null;
            try
            {
                int count = activeCount;
                activeCount = 0;
                for (int i = count - 1; i >= 0; --i)
                {
                    var entry = Entries[i];
                    if (!retryIndeterminate && entry.IndeterminateRetry)
                    {
                        if (retained == null) retained = new List<Entry>();
                        retained.Add(entry);
                        continue;
                    }
                    var outcome = entry.Detach(out var err);
                    if (outcome == Entry.DetachOutcome.RetainForRetry)
                    {
                        entry.IndeterminateRetry = false;
                        if (retained == null) retained = new List<Entry>();
                        retained.Add(entry);
                    }
                    else if (outcome == Entry.DetachOutcome.Indeterminate)
                    {
                        entry.IndeterminateRetry = true;
                        if (retained == null) retained = new List<Entry>();
                        retained.Add(entry);
                        if (err != null)
                        {
                            if (indeterminate == null) indeterminate = new List<Exception>();
                            indeterminate.Add(err);
                        }
                    }
                    else
                    {
                        entry.IndeterminateRetry = false;
                    }
                }
                Entries.Clear();
                hasSingletons = false;
                if (retained != null)
                {
                    for (int i = retained.Count - 1; i >= 0; --i)
                        Entries.Add(retained[i]);
                    activeCount = Entries.Count;
                }
            }
            finally { Closing = false; }

            if (indeterminate != null)
            {
                var unwrapped = indeterminate.ToArray();
                var first = unwrapped[0];
                var ex = new InvalidOperationException(
                    "Event detachment failed in an indeterminate state (" + indeterminate.Count + " error(s)): " + first.Message,
                    first);
                if (unwrapped.Length > 1 && ex.Data != null && !ex.Data.IsReadOnly)
                {
                    ex.Data["XZLua.EventDetachExceptions"] = new AggregateException(unwrapped);
                }
                throw ex;
            }
        }
    }

    public partial class ObjectTranslator
    {
        internal int CountUntrackedLiveDelegateBridges()
        {
            int count = 0;
            foreach (var kv in delegate_bridges)
            {
                object target = kv.Value.Target;
                if (target != null && !Events.TracksBridge(target))
                    ++count;
            }
            return count;
        }

        internal bool HasUntrackedLiveDelegateBridge() => CountUntrackedLiveDelegateBridges() > 0;
    }

    public partial class LuaEnv
    {
        private bool DrainRefQueueLocked()
        {
            bool drained = false;
            var _L = L;
            lock (refQueue)
            {
                while (refQueue.Dequeue(out int reference, out bool isDelegate))
                {
                    drained = true;
                    translator.ReleaseLuaBase(_L, reference, isDelegate);
                }
            }
            return drained;
        }

        private static void RecordDisposeCleanupError(Exception primaryError, Exception cleanupError)
        {
            if (primaryError == null || cleanupError == null) return;
            if (primaryError.Data == null || primaryError.Data.IsReadOnly) return;
            object existing = primaryError.Data["XZLua.DisposeCleanupException"];
            if (existing == null)
            {
                primaryError.Data["XZLua.DisposeCleanupException"] = cleanupError;
            }
            else if (existing is AggregateException agg)
            {
                var all = new List<Exception>(agg.InnerExceptions.Count + 1);
                all.AddRange(agg.InnerExceptions);
                all.Add(cleanupError);
                primaryError.Data["XZLua.DisposeCleanupException"] = new AggregateException(all);
            }
            else if (existing is Exception prev)
            {
                primaryError.Data["XZLua.DisposeCleanupException"] = new AggregateException(prev, cleanupError);
            }
        }

        private bool HasUntrackedLiveDelegateBridgeLocked()
        {
#if THREAD_SAFE || HOTFIX_ENABLE
            lock (luaEnvLock)
            {
                return !disposed && translator != null && translator.HasUntrackedLiveDelegateBridge();
            }
#else
            return !disposed && translator != null && translator.HasUntrackedLiveDelegateBridge();
#endif
        }

        private bool HasLiveUntrackedDelegatesAfterGc(out string leakMessage, out Exception gcError,
            out System.Runtime.ExceptionServices.ExceptionDispatchInfo gcErrorDispatch)
        {
            leakMessage = null;
            gcError = null;
            gcErrorDispatch = null;
            // A finalized LuaTable/LuaFunction waiting in refQueue can keep a C# delegate alive
            // in Lua, and collecting that Lua object can in turn make DelegateBridge instances
            // eligible for CLR finalization (including arbitrarily deep alternating C#<->Lua chains).
            // Continue as long as progress is being made; fail fast (2 stagnant rounds) for real leaks.
            // If a Lua __gc finalizer throws during pre-check, capture the error and STILL finish
            // managed GC + refQueue convergence so already-unreferenced temporary delegates are not
            // misclassified as strongly held external callbacks (AB01).
            const int MaxDisposeGcRounds = 4096;
            int prevUntracked = int.MaxValue;
            int stagnantRounds = 0;
            bool budgetExhausted = false;
            int round = 0;
            Exception firstGcError = null;
            System.Runtime.ExceptionServices.ExceptionDispatchInfo firstGcDispatch = null;

            void CaptureGcError(Exception ex)
            {
                if (firstGcError == null)
                {
                    firstGcError = ex;
                    firstGcDispatch = System.Runtime.ExceptionServices.ExceptionDispatchInfo.Capture(ex);
                }
                else
                {
                    RecordDisposeCleanupError(firstGcError, ex);
                }
            }

            bool RunFullGcCatching()
            {
                try
                {
                    RunFullGcProtected();
                    return false;
                }
                catch (Exception ex)
                {
                    CaptureGcError(ex);
                    return true;
                }
            }

            try
            {
                for (; round < MaxDisposeGcRounds; ++round)
                {
                    bool drained = false;
                    bool gcThrew = false;
                    int untracked = 0;
#if THREAD_SAFE || HOTFIX_ENABLE
                    lock (luaEnvLock)
                    {
                        if (disposed || translator == null) return false;
                        drained = DrainRefQueueLocked();
                        gcThrew = RunFullGcCatching();
                        untracked = translator.CountUntrackedLiveDelegateBridges();
                    }
#else
                    if (disposed || translator == null) return false;
                    drained = DrainRefQueueLocked();
                    gcThrew = RunFullGcCatching();
                    untracked = translator.CountUntrackedLiveDelegateBridges();
#endif
                    if (untracked == 0 && !drained && !gcThrew) return false;
                    // When Lua GC was aborted mid-cycle by a throwing __gc finalizer (AC01),
                    // remaining Lua finalizers have not run yet — never count that as stagnation.
                    if (!drained && !gcThrew && untracked >= prevUntracked)
                    {
                        if (++stagnantRounds >= 2) break;
                    }
                    else
                    {
                        stagnantRounds = 0;
                    }
                    prevUntracked = untracked;
                    System.GC.Collect();
                    System.GC.WaitForPendingFinalizers();
                }
                if (round == MaxDisposeGcRounds) budgetExhausted = true;
                for (int verifyPass = 0; verifyPass < 2; ++verifyPass)
                {
                    bool postDrained = false;
                    bool postThrew = false;
                    bool hasLive = false;
#if THREAD_SAFE || HOTFIX_ENABLE
                    lock (luaEnvLock)
                    {
                        if (disposed || translator == null) return false;
                        postDrained = DrainRefQueueLocked();
                        postThrew = RunFullGcCatching();
                        TickCore(false);
                        hasLive = translator.HasUntrackedLiveDelegateBridge();
                    }
#else
                    if (disposed || translator == null) return false;
                    postDrained = DrainRefQueueLocked();
                    postThrew = RunFullGcCatching();
                    TickCore(false);
                    hasLive = translator.HasUntrackedLiveDelegateBridge();
#endif
                    if (!hasLive) return false;
                    if (verifyPass == 0 && !budgetExhausted && (postDrained || postThrew))
                    {
                        System.GC.Collect();
                        System.GC.WaitForPendingFinalizers();
                        continue;
                    }
                    leakMessage = budgetExhausted
                        ? "try to dispose a LuaEnv with C# callback! (GC did not converge within " + MaxDisposeGcRounds + " rounds)"
                        : "try to dispose a LuaEnv with C# callback!";
                    return true;
                }
                return false;
            }
            finally
            {
                gcError = firstGcError;
                gcErrorDispatch = firstGcDispatch;
            }
        }
    }
}
