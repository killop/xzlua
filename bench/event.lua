function bench_check()
local hits = 0
    local function add(x) hits = hits + x end
    for i = 1, 30000 do
        obj:OnHit('+', add)
        obj:FireHit(1)
        assert(hits == i)
        obj:OnHit('-', add)
        obj:FireHit(1)
        assert(hits == i)
    end
    return "EVENT|hits="..hits.."|after_remove=0"
end
function original_bench_check()
