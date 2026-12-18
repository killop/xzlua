/*
 * Tencent is pleased to support the open source community by making xLua available.
 * Copyright (C) 2016 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License. You may obtain a copy of the License at
 * http://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the specific language governing permissions and limitations under the License.
*/

using System;
using System.Collections;
using System.Collections.Generic;

namespace XLua
{
    public partial class ObjectPool
    {
        public object this[int index] => Get(index);

        // Weak subscription identity belongs to the current occupant only.
        internal WeakReference Publisher(int index)
        {
            if (TryNativePublisher(index, out var nativePub)) return nativePub;
            var page = pages[index / Size];
            if (page.Publishers == null) page.Publishers = new WeakReference[Size];
            ref var publisher = ref page.Publishers[index % Size];
            return publisher ?? (publisher = new WeakReference(Get(index)));
        }

        public int Check(int check_pos, int max_check, Func<object, bool> checker, Dictionary<object, int> reverse_map)
        {
            if (TryNativeCheck(check_pos, max_check, checker, out int nextPos)) return nextPos;
            if (count == 0)
            {
                return 0;
            }
            for (int i = 0; i < Math.Min(max_check, count); ++i)
            {
                check_pos %= count;
                if (pages[check_pos / Size].Roots == null)
                {
                    check_pos += Size - check_pos % Size;
                    continue;
                }
                var current = Get(check_pos);
                if (!Object.ReferenceEquals(current, null))
                {
                    if (!checker(current))
                    {
                        object obj = Replace(check_pos, null);
                        int obj_index;
                        if (reverse_map.TryGetValue(obj, out obj_index) && obj_index == check_pos)
                        {
                            reverse_map.Remove(obj);
                        }
                    }
                }
                ++check_pos;
            }

            return check_pos %= count;
        }
    }
}