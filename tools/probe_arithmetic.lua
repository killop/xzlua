-- Run unchanged in stock Lua and both interpreter configurations.
local function arithmetic(n)
    local x, y = 0, 0.125
    for i = -n, n do
        x = x + i * 7 - i // 3
        y = y * 0.5 + i / 4
    end
    return x, y
end

local function sum(n)
    if n == 0 then return 0 end
    return sum(n - 1) + n
end

local a, b = arithmetic(17)
assert(a == 12 and b == 8.000000000280124)
assert(sum(400) == 80200)
local function expression(v)
    return v % 5 - v / 2 + v * 3
end
assert(expression(-7) == -14.5)
local function overflow(v)
    return v * 2 + 1
end
assert(overflow(math.maxinteger) == -1)
assert(not pcall(function(v) return v // 0 + 1 end, 5))

-- All fetches, even the direct continuations, must observe debug hooks.
local traced, calls, returns = 0, 0, 0
local function hook(event)
    if event == "count" then traced = traced + 1 end
    if event == "call" then calls = calls + 1 end
    if event == "return" then returns = returns + 1 end
end
debug.sethook(hook, "cr", 1)
local x, y = arithmetic(17)
local z = sum(20)
debug.sethook()
assert(x == a and y == b and z == 210)
-- Event totals for this region in the pinned Tencent Lua 5.3 interpreter.
assert(traced == 422 and calls == 23 and returns == 23)

-- Yield on the first arithmetic instruction. The addition must run once.
local hits = 0
local obj = setmetatable({}, {__mul=function(_, n)
    hits = hits + 1
    return coroutine.yield(n)
end})
local co = coroutine.create(function() return obj * 6 + 3 end)
local ok, value = coroutine.resume(co)
assert(ok and value == 6)
ok, value = coroutine.resume(co, 8)
assert(ok and value == 11 and hits == 1)

-- Cached reads cannot skip a subsequent lookup, hook or metamethod.
local root = {node={leaf={value=7}}}
local function read() return root.node.leaf.value + 3 end
assert(read() == 10 and read() == 10)
root.node.leaf = {value=9}
assert(read() == 12)
root.node.leaf.value = nil
local misses = 0
setmetatable(root.node.leaf, {__index=function(_, key)
    assert(key == "value")
    misses = misses + 1
    return 11
end})
assert(read() == 14 and misses == 1)
root.node = {leaf={value=1}}
assert(read() == 4 and misses == 1)
local steps = 0
debug.sethook(function() steps = steps + 1 end, "", 1)
local observed = read()
debug.sethook()
assert(observed == 4 and steps == 10)

local function one(v) return v + 1 end
local function many(v) return v + 1, v + 2 end
local p, q = one(9)
assert(p == 10 and q == nil)
local r = many(14)
assert(r == 15)
assert(select("#", many(4)) == 2)
one(1)
return true
