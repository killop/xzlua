-- Untimed consistency check on the exact Release players. Exercise a working
-- set larger than both caches, then reuse keys from another coroutine.
function bench_check()
    local function run(first)
        for i=first,first+4095 do
            local suffix = tostring(i)
            local key = string.rep("界", i%90)..suffix
            local units = i%90 + #suffix
            local target = i%2 == 0 and obj or other
            assert(target:StrLen(key)==units)
            local x = i%2 == 0 and key or i
            assert(target:Overload(x)==(i%2 == 0 and units or i+1))
            dict:set_Item(key,i)
            target.StrField = key
            if i%64 == 0 then collectgarbage("collect") end
            assert(target.StrField==key and dict:get_Item(key)==i)
            local a = CustomVec3(1,2,3)
            local b = a
            b.x,b.y = i,-i
            assert(a.x==i and a.y==-i and a.z==3)
        end
        assert(not pcall(obj.Overload,obj,nil))
        assert(not pcall(dict.set_Item,dict,nil,1))
        assert(obj:Overload(3)==4 and obj:Overload("火箭🚀")==4)
    end
    run(1)
    local ok, err = coroutine.resume(coroutine.create(function() run(4097) end))
    assert(ok,err)
    for i=1,8192 do
        local key = string.rep("界", i%90)..i
        assert(dict:get_Item(key)==i)
    end
    return "INPUTS|keys=8192|gc=128|alias=ok"
end
function original_bench_check()
