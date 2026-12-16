-- One input and one observer for all hosts. A dash means cross-host and
-- cold/hot comparison only. Independent expectations catch shared errors.
local rows = {}
local function hex(s)
    return (s:gsub('.', function(c) return string.format('%02X', string.byte(c)) end))
end
local function encode(x)
    local t = type(x)
    if t == 'nil' then return 'nil' end
    if t == 'boolean' then return tostring(x) end
    if t == 'string' then return 's:'..hex(x) end
    if t == 'number' then
        if math.type(x) == 'integer' then return 'i:'..tostring(x) end
        if x ~= x then return 'f:nan' end
        return 'f:'..hex(string.pack('>d', x))
    end
    if t == 'userdata' and not tostring(x):find('0x') then return 'u:'..hex(tostring(x)) end
    error('unsupported parity value '..t)
end
local function tuple(...)
    local out = {}
    for i=1,select('#',...) do out[i] = encode(select(i,...)) end
    return table.concat(out, ',')
end
local function record(id, value, expected)
    rows[#rows+1] = id..'|'..value..'|'..(expected or '-')
end
local function errorKind(reason)
    local msg = tostring(reason)
    for _,key in ipairs({'reject-call','reject-set','parity-once','invalid arguments','invalid argument',
                         'invalid cast','cannot convert','overflow','out of range','number expected'}) do
        if msg:lower():find(key, 1, true) then return 'error:'..type(reason)..':'..key end
    end
    -- Do not conflate unrecognised failures with known argument rejection.
    return 'error:'..type(reason)..':'..hex(msg:match('^[^\r\n]*'))
end
local function attempt(fn, ...)
    local r = table.pack(pcall(fn,...))
    if not r[1] then return errorKind(r[2]) end
    return 'ok:'..tuple(table.unpack(r,2,r.n))
end

local inputs = {
    {'zero',0}, {'negative',-1}, {'one',1}, {'negative-zero',-0.0},
    {'integral-float',3.0}, {'fraction',3.9}, {'negative-fraction',-3.9},
    {'single-exact',16777216}, {'single-round',16777217},
    {'i32-min',-2147483648}, {'i32-below',-2147483649},
    {'i32-max',2147483647}, {'i32-above',2147483648},
    {'u32-max',4294967295}, {'u32-above',4294967296},
    {'double-exact',9007199254740992}, {'double-round',9007199254740993},
    {'i64-min',math.mininteger}, {'i64-max',math.maxinteger},
    {'tiny',0x1p-149}, {'subnormal',0x1p-1074}, {'single-overflow',0x1p128},
    {'infinity',math.huge}, {'negative-infinity',-math.huge}, {'nan',0/0},
    {'numeric-string','17'}, {'text','测\0试'}, {'boolean',true}, {'nil',nil},
}
local methods = {'I32','U32','I64','U64','F32','F64','Route'}
local slots = {'Field','Property','Single','Wide'}
local function add(x) return actor:Add(x,1) end
local function echo(fn,x) return fn(target,x) end
local function write(k,x) target[k] = x end
local function read(k) return target[k] end
local function accepted(value, observed)
    return 'ok:'..tuple(value)..';'..tuple(1,observed)
end
local rejected='error:string:invalid arguments;'..tuple(0,'none')
local anchors = {
    ['I32.i32-min']=accepted(-2147483648,'-2147483648'),
    ['I32.i32-max']=accepted(2147483647,'2147483647'),
    ['I32.nil']=rejected, ['I32.numeric-string']=rejected,
    ['U32.u32-max']=accepted(4294967295,'4294967295'),
    ['I64.double-round']=accepted(9007199254740993,'9007199254740993'),
    ['I64.i64-min']=accepted(math.mininteger,'-9223372036854775808'),
    ['I64.i64-max']=accepted(math.maxinteger,'9223372036854775807'),
    ['F32.single-round']=accepted(16777216.0,'4B800000'),
    ['F32.tiny']=accepted(0x1p-149,'00000001'),
    ['F64.double-round']=accepted(9007199254740992.0,'4340000000000000'),
    ['F64.negative-zero']=accepted(-0.0,'8000000000000000'),
    ['Route.text']=accepted(3,'string'),
}
local function phase(prefix)
    for _,v in ipairs(inputs) do
        local id,x = v[1],v[2]
        for _,k in ipairs(methods) do
            target.Hits, target.Observed = 0, 'none'
            local status = attempt(echo,target[k],x)
            local key=k..'.'..id
            record(prefix..'.'..key,status..';'..tuple(target.Hits,target.Observed),anchors[key])
        end
        for _,k in ipairs(slots) do
            target[k] = 23
            local status = attempt(write,k,x)
            record(prefix..'.'..k..'.'..id,status..';'..attempt(read,k))
        end
        actor.Signatures,actor.IntCalls,actor.DoubleCalls = 0,0,0
        local status = attempt(add,x)
        local selected = tuple(actor.Signatures,actor.IntCalls,actor.DoubleCalls)
        local expected
        if type(x)=='number' then
            expected = math.type(x)=='integer' and x>=-2147483648 and x<=2147483647
                and tuple(1,1,0) or tuple(2,0,1)
        end
        record(prefix..'.overload.'..id,selected,expected)
        record(prefix..'.sum.'..id,status)
    end
end

phase('initial')
local function warm(n)
    local sum=0
    for i=1,n do
        target.Field=i
        target.Property=target.Field
        sum=sum+target:Route(i)+target:I32(i)+target:Once(i)+actor:Add(i,1)+target.Property
    end
    return sum
end
for i=1,3 do record('warm.'..i,tuple(warm(10000)),tuple(250035000)) end
-- Match the VM's scalar loop shape. A throwing call must never be replayed.
local T = CS.XZControl.ParityTarget
local step = T.Step
local function pure(n)
    local s=0
    for i=1,n do s=s+i end
    return s
end
local function loop(f,n)
    local s=0
    for i=1,n do s=s+f(i,3) end
    return s
end
record('loop.lua',tuple(pure(10000)),tuple(50005000))
T.Calls,T.FailAt = 0,0
record('loop.host',tuple(loop(step,10000),T.Calls),tuple(50035000,10000))
T.Calls,T.FailAt = 0,8192
local failure=attempt(loop,step,10000)
record('loop.exception',failure..';'..T.Calls,'error:string:parity-once;8192')
T.Calls,T.FailAt = 0,0
record('loop.recovery',tuple(loop(step,10),T.Calls),tuple(85,10))

-- Change argument shape at the same warmed site, including rejection and recovery.
local function varying(f,n,x)
    local s=0
    for i=1,n do s=s+f(i,x) end
    return s
end
local function direct(f,n,x) return f(1,x)+f(2,x) end
local function observe(fn,x)
    T.Calls=0
    local status=attempt(fn,step,2,x)
    return status..';'..T.Calls
end
record('switch.warm',tuple(varying(step,10000,3)),tuple(50035000))
for _,v in ipairs(inputs) do
    local reference=observe(direct,v[2])
    record('switch.'..v[1],observe(varying,v[2]),reference)
end
record('switch.recovery',observe(varying,3),'ok:i:9;2')
phase('hot')

record('ref.out',tuple(actor:Adjust(5)),tuple(13,7,14))
record('out.trailing',tuple(target:Output(7)),tuple(8,14))
record('params.default',tuple(target:First('17')),tuple(17))
record('reentry',tuple(actor:Again(function(x) return target:I32(x)+1 end)),tuple(22))
local failed=attempt(function() actor:Fail() end)
record('fault.method',failed..';'..actor.ThrowCalls,'error:string:reject-call;1')
failed=attempt(function() actor.Reject=4 end)
record('fault.setter',failed..';'..actor.SetCalls,'error:string:reject-set;1')
target.Hits=0
failed=attempt(function() return target:Once(-1) end)
record('fault.once',failed..';'..target.Hits,'error:string:parity-once;1')
record('fault.recovery',tuple(target:Once(9),target.Hits),tuple(9,2))

local calls=0
local function handler() calls=calls+1 end
actor:Changed('+',handler)
actor:Raise()
actor:Changed('-',handler)
actor:Raise()
record('event.release',tuple(calls,actor.Count,actor.Removes),tuple(1,0,1))
local V=CS.UnityEngine.Vector3
actor.Position=V(1.5,2.25,-3.5)
local p=actor.Position
p.x=7.5
record('struct.copy',tuple(actor.Position.x,p.x),tuple(1.5,7.5))
actor.Position=actor:Shift(p)
record('struct.writeback',tuple(actor.Position.x,actor.Position.y,actor.Position.z),tuple(8.5,3.25,-2.5))
local thread=coroutine.create(function() return target:Route(19),target:Route('abc') end)
record('coroutine',tuple(coroutine.resume(thread)),tuple(true,19,3))

parity_token={id=41}
function parity_refs()
    local count=0
    for _,v in pairs(debug.getregistry()) do if rawequal(v,parity_token) then count=count+1 end end
    return count
end
return table.concat(rows,'\n')
