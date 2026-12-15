-- Loaded through the existing -verifyWorkloads hook after BenchSuite's locals.
-- One fixed amount of work per sample on every host. Verify after timing.
function bench_check()
    local clock = CS.System.Diagnostics.Stopwatch.GetTimestamp
    local frequency = CS.System.Diagnostics.Stopwatch.Frequency
    local rows = {string.format("EXT|%d", frequency)}
    local function measure(id, n, expected, fn)
        collectgarbage("collect")
        fn(n // 10)
        local ticks = {}
        for r = 1, 5 do
            local start = clock()
            local actual = fn(n)
            local elapsed = clock() - start
            assert(actual == expected, string.format("#%d expected %d, got %s", id, expected, tostring(actual)))
            assert(elapsed > 0, "invalid clock")
            ticks[r] = string.format("%d", elapsed)
        end
        rows[#rows+1] = string.format("%d|%d|%d|%s", id, n, expected, table.concat(ticks, ","))
    end

    other.IntField = 19
    local targets = {obj, other}
    measure(41, 120000, 1560000, function(n)
        local sum = 0
        for i=1,n do sum = sum + targets[i%2+1].IntField end
        return sum
    end)
    measure(42, 300000, 45000450000, function(n)
        local sum = 0
        for i=1,n do
            obj.IntField = i
            obj.IntProp = obj.IntField + 1
            sum = sum + obj.IntProp
        end
        return sum
    end)
    local add = obj.Add
    measure(43, 60000, 1800210000, function(n)
        local sum = 0
        for i=1,n do sum = sum + add(obj,i,3) end
        return sum
    end)
    measure(44, 60000, 900240000, function(n)
        local sum = 0
        for i=1,n do
            local arg = i%2 == 0 and i or "ranger"
            sum = sum + obj:Overload(arg)
        end
        return sum
    end)
    measure(45, 30000, 1350075000, function(n)
        local sum = 0
        for i=1,n do
            local value, doubled = obj:ComputeOut(i)
            sum = sum + obj:Add(value,doubled)
        end
        return sum
    end)
    measure(46, 50000, 200000, function(n)
        local sum = 0
        for i=1,n do sum = sum + obj:StrLen("火焰骑士") end
        return sum
    end)
    local keys = {}
    for i=1,128 do keys[i] = string.format("item:%03d",i) end
    measure(47, 64000, 512000, function(n)
        local sum = 0
        for i=1,n do sum = sum + obj:StrLen(keys[i%128+1]) end
        return sum
    end)
    measure(48, 20000, 100000, function(n)
        local sum = 0
        for i=1,n do
            obj.StrField = i%2 == 0 and "hero" or "护盾"
            sum = sum + #obj.StrField
        end
        return sum
    end)
    local long = string.rep("abcdefgh",16)
    measure(49, 50000, 6400000, function(n)
        local sum = 0
        for i=1,n do sum = sum + obj:StrLen(long) end
        return sum
    end)
    measure(50, 120000, 7200060000, function(n)
        local sum = 0
        for i=1,n do
            local k = i%5
            arr[k] = i
            sum = sum + arr[k]
        end
        return sum
    end)
    measure(51, 120000, 7200060000, function(n)
        local sum = 0
        for i=1,n do
            local k = i%3
            list[k] = i
            sum = sum + list[k]
        end
        return sum
    end)
    local stats = {"hp","mp","atk","def"}
    measure(52, 80000, 17460000, function(n)
        local sum = 0
        for i=1,n do sum = sum + dict:get_Item(stats[i%4+1]) end
        return sum
    end)
    measure(53, 30000, 450015000, function(n)
        local sum = 0
        for i=1,n do
            dict:set_Item("hp",i)
            sum = sum + dict:get_Item("hp")
        end
        return sum
    end)
    dict:set_Item("hp",500)
    measure(54, 20000, 540000, function(n)
        local sum = 0
        for i=1,n do
            local point = obj:MoveUnityVec3(uv1+uv2)
            sum = sum + point.x + point.y + point.z
        end
        return sum
    end)
    measure(55, 20000, 540000, function(n)
        local sum = 0
        for i=1,n do
            local point = obj:MoveCustomVec3(cv1+cv2)
            sum = sum + point.x + point.y + point.z
        end
        return sum
    end)
    measure(56, 12000, 72006000, function(n)
        local sum = 0
        for i=1,n do
            local pos = trans.position
            pos.x = i
            trans.position = pos
            sum = sum + trans.position.x
        end
        return sum
    end)
    local hits = 0
    local function listener(weight)
        return function(x) hits = hits + weight*x end
    end
    local listeners = {}
    for i=1,4 do
        listeners[i] = listener(i)
        obj:OnHit("+",listeners[i])
    end
    measure(57, 12000, 120000, function(n)
        hits = 0
        for i=1,n do obj:FireHit(1) end
        return hits
    end)
    for i=1,4 do obj:OnHit("-",listeners[i]) end
    local function nested(x) hits = hits + obj:Add(x,2) end
    obj:OnHit("+",nested)
    measure(58, 25000, 75000, function(n)
        hits = 0
        for i=1,n do obj:FireHit(1) end
        return hits
    end)
    obj:OnHit("-",nested)
    hits = 0
    obj:FireHit(1)
    assert(hits == 0, "event cleanup")

    measure(59, 50, 25000, function(n)
        local total = 0
        for frame=1,n do
            for i=0,999 do
                if ecsPos[i].x < 50 then total = total + 1 end
            end
        end
        return total
    end)
    measure(60, 1000, 4730000, function(n)
        local sum = 0
        for batch=1,n do
            defender.Hp = 10000
            for i=1,20 do
                local dmg = attacker.Atk + dict:get_Item("atk") - defender.Def
                if i%4 == 0 then dmg = dmg + dmg * attacker.CritPct // 100 end
                defender:ApplyDamage(dmg)
            end
            sum = sum + defender.Hp
        end
        return sum
    end)
    rows[#rows+1] = "DONE_OK"
    return table.concat(rows, "\n")
end
function original_bench_check()
