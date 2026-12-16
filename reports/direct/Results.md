# 0.2.6 共享原生调用与 ZLua 对照

Unity 2022.3.62f2、Win64 x64、Editor Mono 与 Release IL2CPP。参照组 Z 为 Code Philosophy [ZLua 1.2.0](../../baselines/zlua.json)，提交 `53c47d0`，A 为[腾讯 xLua v2.1.16](../../baselines/xlua.json)。D 保留腾讯原插件，D+ 使用标准 Lua 5.3.5 和共享桥接。E1、E2 分别使用 ZLuaVM 解释器和 JIT。测试工程、缓存和日志都在 D 盘项目 `test` 目录内，串行执行。

## 11 项直接对照

[ZLua 为 1×](vs-Z.csv) · [xLua 为 1×](vs-A.csv) · [原始分轮数据和构建标识](ops.json) · [0.2.5 原始数据](before.json)

| 平台 | 版本 | 中位数领先 | 同轮领先 | 几何平均 | 最小倍数 |
| --- | --- | --- | --- | --- | --- |
| IL2CPP | D | 0/11 | 0/55 | 0.354× | params 0.210× |
| IL2CPP | D+ | 11/11 | 54/55 | 1.324× | field 1.044× |
| IL2CPP | E1 | 11/11 | 54/55 | 1.748× | cached 1.268× |
| IL2CPP | E2 | 11/11 | 55/55 | 1.747× | cached 1.275× |
| Editor | D | 11/11 | 33/33 | 2.524× | setProperty 1.308× |
| Editor | D+ | 11/11 | 33/33 | 2.432× | setProperty 1.119× |
| Editor | E1 | 11/11 | 33/33 | 2.266× | setProperty 1.089× |
| Editor | E2 | 11/11 | 33/33 | 2.242× | setProperty 1.062× |

速度为同平台 ZLua 耗时除以目标耗时，越高越好。每项都执行[相同的 Lua 负载](../../tools/BindingBench.cs)，包含 Lua 循环、取成员、函数调用和结果校验。每个进程先预热 20,000 次，再取五批各 20,000 次的中位数。Editor 取三轮独立进程、Player 取五轮独立进程的中位数。轮换启动次序，Player 中的 A 单独追加五轮。旧包基线取三轮。表中统计先计算再舍入。

**IL2CPP 耗时**，单位为 ns/次。

| 操作 | ZLua | D+ 旧 | D+ 新 | E1 旧 | E1 新 | E2 旧 | E2 新 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| field | 36.1 | 38.8 | 34.6 | 21.1 | 21.5 | 20.1 | 21.1 |
| property | 36.9 | 39.6 | 33.8 | 19.3 | 19.3 | 19.2 | 21.1 |
| setField | 40.8 | 37.6 | 34.7 | 19.9 | 23.1 | 22.3 | 24.4 |
| setProperty | 40.8 | 42.2 | 34.3 | 22.1 | 22.1 | 23.2 | 22.2 |
| method | 42.7 | 47.4 | 39.2 | 107.9 | 33.1 | 105.5 | 33.0 |
| cached | 41.6 | 34.0 | 33.2 | 110.5 | 32.8 | 104.0 | 32.6 |
| overload | 68.1 | 47.6 | 41.2 | 116.6 | 32.8 | 117.0 | 32.7 |
| packed | 110.8 | 261.9 | 105.2 | 208.1 | 77.2 | 213.4 | 75.4 |
| optional | 59.1 | 129.7 | 42.7 | 118.7 | 36.0 | 117.0 | 34.1 |
| ranked | 92.9 | 415.9 | 45.7 | 392.8 | 38.8 | 400.4 | 36.8 |
| params | 195.6 | 978.2 | 95.0 | 960.0 | 83.7 | 927.7 | 85.9 |

**IL2CPP 相对原版 ZLua 的速度**

| 操作 | ZLua | D+ | E1 | E2 |
| --- | --- | --- | --- | --- |
| field | 1.000× | 1.044× | 1.680× | 1.710× |
| property | 1.000× | 1.094× | 1.917× | 1.749× |
| setField | 1.000× | 1.174× | 1.760× | 1.674× |
| setProperty | 1.000× | 1.187× | 1.841× | 1.836× |
| method | 1.000× | 1.090× | 1.291× | 1.297× |
| cached | 1.000× | 1.251× | 1.268× | 1.275× |
| overload | 1.000× | 1.652× | 2.075× | 2.081× |
| packed | 1.000× | 1.053× | 1.434× | 1.470× |
| optional | 1.000× | 1.383× | 1.642× | 1.734× |
| ranked | 1.000× | 2.032× | 2.395× | 2.525× |
| params | 1.000× | 2.059× | 2.335× | 2.277× |

与 0.2.5 对比，E1 写字段和 E2 的部分字段、属性操作耗时中位数上升，仍快于原版 ZLua。新旧包分别计时，不能仅凭这组数值区分代码影响和系统波动。

D+ 最接近持平的是字段读取和结构体回传。D+ 第一轮和 E1 第三轮的结构体回传分别耗时 174.6 ns 和 125.6 ns，高于对应轮次的 ZLua。小幅领先可能随机器和运行条件变化。D 在 IL2CPP 的 11 项均落后于 ZLua。该模式只使用上游 DLL，调用要经过托管回调。Editor 中各模式在这 11 项都快于 ZLua，仍有多项慢于 xLua。

## 执行规则和验证

- 保留现有绑定器，复用已选中的方法、默认值和精确参数形状。ZLuaVM 的尾调用也能使用已有调用器。标准 Lua 在已验证的命名成员访问中减少中间调用帧。三种原生后端共用[调用和回退规则](../../docs/binding.md)。支持范围仅限已核对的签名和 Win64 ABI。
- [八个宿主的结果](parity.json)与[上一版](../compact/parity.json)的 809 条观察逐条相同。每个宿主另外在两个环境中检查默认值与完整参数、非 ASCII 字符串、不同长度数组、参数保留、错误的接收者、严格类型、异常只触发一次、调用栈恢复。三个桥接版 Player 检查四次调用的原生命中增量，防止回退掩盖路径缺失。
- [包和源码校验](builds.json)覆盖四种 UPM 和 Assets 产物。原插件组源码及 DLL 不变，三个桥接版共享 Layout.cs。部署时需替换整包，不可沿用旧插件。

## 独立的 xLua 60 项与 GC 回归

[xLua 为 1× 的 60 项倍数](Scale60.csv) · [分配读数](GC60.csv) · [原始计时及构建](scale60.json)

60 项套件使用 xLua 的 `LuaEnv`、委托与接口代理等 API，原版 ZLua 没有这套接口。这里单独以 xLua 为基准。统一使用本版四个包，Editor 和 Player 各三轮，每轮五批。速度按单项耗时的中位数换算再取几何平均。分配取每项所有批次最大值，Editor 计主线程 GC.Alloc 事件次数，Player 计托管分配字节。零读数不代表 Unity 进程不分配内存。

| 版本 | Editor 倍速 | 领先 | 零分配读数 | IL2CPP 倍速 | 领先 | 零分配读数 |
| --- | --- | --- | --- | --- | --- | --- |
| D | 0.851× | 16/60 | 56/60 | 0.885× | 18/60 | 56/60 |
| D+ | 1.047× | 24/60 | 57/60 | 2.712× | 60/60 | 59/60 |
| E1 | 1.229× | 27/60 | 57/60 | 5.701× | 60/60 | 59/60 |
| E2 | 1.516× | 26/60 | 57/60 | 15.454× | 60/60 | 58/60 |

三个原生版本的 IL2CPP 非零读数如下。

- D+ #26 订阅与退订，三轮每批最大值依次为 2272、0、0 字节。
- E1 #47 128 个短字符串轮换，三轮每批最大值依次为 0、1680、6960 字节。
- E2 #26 订阅与退订，三轮每批最大值依次为 0、2272、0 字节。
- E2 #47 128 个短字符串轮换，三轮每批最大值依次为 0、7200、15024 字节。

`params` 所需的独立数组不属于这 60 项的分配样本。上述分配量无法推断整个 Unity 进程峰值。[0.2.6 D+ 进程内存、GC 与代码体积](resources/Results.md)记录了千类型和常驻表实测。历史数据见 [0.2.5 内存对照](../zlua-memory/Results.md)。

## 复跑

`--require-zlua D+ E1 E2` 在保存各轮数据和倍数表后，按指定版本、平台、项目逐个比较未舍入的中位数。低于 1× 会报错并列出具体项目。将 D 也加入这条命令会使本次验收失败。

在项目根目录使用与本报告相同的 Unity，设置 `$unity` 指向 Unity.exe。测试路径必须落在本项目 D 盘的 `test` 下，每批用新的子目录。下列命令串行执行。

~~~powershell
$dist = 'dist/0.2.6/upm'
$work = 'test/recheck-026'
$env:TEMP = $env:TMP = $env:TMPDIR = (New-Item -ItemType Directory -Path "$work/temp" -Force).FullName
$env:UPM_CACHE_ROOT = (New-Item -ItemType Directory -Path "$work/upm" -Force).FullName
$env:BEE_CACHE_DIRECTORY = (New-Item -ItemType Directory -Path "$work/bee" -Force).FullName
foreach ($mode in 'A','Z','D','D+','E1','E2') {
    python -B tools/binding_bench.py $mode --work "$work/direct" --dist $dist --unity $unity
}
python -B tools/binding_bench.py measure --all-profiles --require-zlua D+ E1 E2 --player-runs 5 --editor-runs 3 --work "$work/direct" --dist $dist --unity $unity
python -B tools/parity.py all --work "$work/parity" --dist $dist --unity $unity
foreach ($mode in 'A','D','D+','E1','E2','measure') {
    python -B tools/scale_bench.py $mode --work "$work/scale" --dist $dist --unity $unity --runs 3
}
python -B -m unittest discover -s tools
~~~
