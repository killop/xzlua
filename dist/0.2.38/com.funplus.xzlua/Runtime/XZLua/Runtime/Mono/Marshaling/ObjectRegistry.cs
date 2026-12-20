// Copyright 2026 Code Philosophy
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

using System;
using System.Collections.Generic;

namespace XLua
{
    public partial class ObjectPool
    {
        private sealed partial class ObjectSlotRegistry
        {
            private const int InitialCapacity = 1024;
            private ObjectSlot[] _slots = Array.Empty<ObjectSlot>();
            private int _nextSlotIndex;
            private readonly Stack<uint> _freeSlots = new Stack<uint>();

            public uint Register(object obj, Type viewType)
            {
                uint slotIndex = AllocateSlot();
                _slots[slotIndex] = new ObjectSlot { Obj = obj, ViewType = viewType };
                return slotIndex;
            }

            public void Unregister(uint slotIndex)
            {
                if (slotIndex >= (uint)_nextSlotIndex)
                {
                    return;
                }

                _slots[slotIndex] = default;
                _freeSlots.Push(slotIndex);
            }

            public ObjectSlot Get(uint slotIndex)
            {
                if (slotIndex >= (uint)_nextSlotIndex)
                {
                    return default;
                }

                return _slots[slotIndex];
            }

            public void Clear()
            {
                Array.Clear(_slots, 0, _nextSlotIndex);
                _nextSlotIndex = 0;
                _freeSlots.Clear();
            }

            private uint AllocateSlot()
            {
                if (_freeSlots.Count > 0)
                {
                    return _freeSlots.Pop();
                }

                if (_nextSlotIndex >= _slots.Length)
                {
                    EnsureCapacity(_nextSlotIndex + 1);
                }

                return (uint)_nextSlotIndex++;
            }

            private void EnsureCapacity(int minCapacity)
            {
                if (minCapacity <= _slots.Length)
                {
                    return;
                }

                int newCapacity = _slots.Length == 0 ? InitialCapacity : _slots.Length;
                while (newCapacity < minCapacity)
                {
                    newCapacity *= 2;
                }

                Array.Resize(ref _slots, newCapacity);
            }
        }

        private struct ObjectSlot
        {
            public object Obj;
            public Type ViewType;
        }

    }
}
