function bench_check()
local expected = {}
    local function f32(x) return (string.unpack("<f", string.pack("<f", x))) end
    for i = 0, 999 do
        local p, v = obj.EcsPos[i], obj.EcsVel[i]
        expected[i] = { f32(p.x+v.x), f32(p.y+v.y), f32(p.z+v.z) }
    end
    local x = bench_game_ecs_1000(1)
    for i = 0, 999 do
        local p, e = obj.EcsPos[i], expected[i]
        assert(p.x == e[1] and p.y == e[2] and p.z == e[3])
    end
    local before = obj.Defender.Hp
    local total = bench_game_combat_pipeline(20)
    assert(x == expected[999][1] and before == 10000 and obj.Defender.Hp == 6600 and total == 164600)
    return "positions=1000/1000 last_x="..x.." hp="..before.."->"..obj.Defender.Hp.." total_hp="..total
end
function original_bench_check()
