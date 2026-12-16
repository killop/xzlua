-- Use the same benchmark objects for repeatedly crossing the bridge.
gc_token = {id=41}
function gc_refs(a,b)
    local count = 0
    for k,v in pairs(debug.getregistry()) do
        if type(k)=='number' and rawequal(v,gc_token) then count=count+1 end
    end
    return count
end

function gc_stress(n)
    bench_event_add_remove(64)
    assert(bench_event_fire(64) == 64)
    bench_inst_method_int(n)
    bench_uvec3_method(n)
    bench_dict_indexer_get(n)
    bench_inst_method_str(n)
    bench_game_ecs_1000(1)
end
