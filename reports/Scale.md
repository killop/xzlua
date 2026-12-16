# 大规模绑定与双端验收

本页保留自动拆包前的规模曲线与性能表。当前验收见[共享绑定与实测](Binding.md)。

2026-12-15，Unity 2022.3.62f2，Windows x64。Player 使用 IL2CPP Release、Minimal，Editor 使用 Mono。原始统计见[规模与进程分布](scale.json)、[60 项速度倍数](Scale60-before-upm.csv)、[速度与 GC 计数](scale60-before-upm.json)、[干净工程](automatic-before-upm.json)和[双端差分](parity-before-upm.json)。

## 结论

相同方法集合的开放接收者共用生成逻辑。保留真实类型、参数方向、返回值和运行时选择的 MethodInfo。整组签名不同的类型仍可能生成部分相同的工厂。字段、事件、构造和方法使用同一索引。环境只在需要时准备具体调用，原生快路径继续用现有的能力检查。[绑定生命周期](../docs/binding.md)记录了规则和升级兼容方式。

当前保留 C# 生成器。固定布局下，改造前 IL2CPP 已经只生成一份目标引用接收者加 float 的通用 Procedure 定义。大幅下降的是集中注册开销、工厂分支和泛型登记项。引入额外的 C++ 生成链还没有可证实的净收益。实际差距仍包括类型触达后的托管留存、索引和具体字段访问代码、部分 Editor 热调用。不同工程的结果不足以将这些差距归因于一个后端。

## 新旧同机对照

固定布局的 E2 Player，交替运行新旧二进制，各四次，顺序逐轮反转。每次启动新进程。下表取中位数。首个对象是从 Lua 执行一次构造，首读是单独读取并校验字段的增量。后续触达包含其余类型的查找、构造、调用、字段读取和断言。热调用包含 Lua 循环，按 10,000 次 Move0 平摊。分布见 JSON 中的 interleaved。

| 类型数 | 版本 | 首个对象 ms | 首读 ms | 空环境到首读托管增量 KiB | 后续触达 ms | 全部触达后托管 MiB | 热调用 ns |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1000 | 旧 | 19.376 | 0.020 | 1172 | 109.203 | 21.73 | 96.28 |
| 1000 | 新 | 0.704 | 0.047 | 32 | 95.757 | 13.57 | 98.69 |
| 5000 | 旧 | 94.978 | 0.025 | 5580 | 1023.504 | 108.24 | 100.31 |
| 5000 | 新 | 1.404 | 0.049 | 96 | 540.067 | 66.61 | 97.54 |

5,000 类的首次访问在旧实现中会查到 10,000 个字段登记项和 5,000 个事件登记项。新实现访问首个字段时创建一个托管读访问器，没有事件绑定。D+ Player 可直接命中原生字段入口，托管读访问器应为零，另由双环境差分用例核实原生命中。首次读字段有小幅额外开销。热调用在两个规模上有升有降。

## 构建规模

A 为固定布局，每个类含 18 个同签名方法、1 个字段和 1 个事件。B 为混合布局，每个类声明 20 个成员，另加共享 Point 结构体，包含重载、属性、ref/out、事件、字段和 5 种 Custom 形状。均不计隐式构造、自动生成访问器和后备字段。负载按固定顺序生成。计时回放只触达每类的构造、Value 和 Move0，其他成员影响生成及绑定规模。

| 组别 | 版本 | 工厂分支 | 签名源码 B | GameAssembly.dll B | 元数据 B | GenericInstTable | GenericMethodFunctions | MethodSpecTable | 构建 s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A100/D | 旧 | 100 | 54904 | 9238016 | 2354776 | 1633 | 9017 | 11378 | 46.0 |
| A100/D | 新 | 1 | 48359 | 9236992 | 2357532 | 1541 | 9017 | 11387 | 68.5 |
| A1000/E2 | 旧 | 1000 | 544504 | 11627008 | 3619844 | 4361 | 9409 | 14488 | 46.2 |
| A1000/E2 | 新 | 1 | 472643 | 10721792 | 3626928 | 3369 | 9409 | 14501 | 60.7 |
| A5000/E2 | 旧 | 5000 | 2720504 | 21237248 | 9191248 | 16361 | 9409 | 26488 | 411.4 |
| A5000/E2 | 新 | 1 | 2343223 | 16643072 | 9221796 | 11369 | 9409 | 26501 | 90.4 |
| A10000/E2 | 新 | 1 | 4685927 | 24056832 | 16215336 | 21369 | 9409 | 41501 | 170.2 |
| Actrl10000/E2 | 旧 | 0 | 506 | 12816384 | 14093240 | 1360 | 9374 | 11453 | 113.8 |
| Actrl10000/E2 | 新 | 0 | 403 | 12822016 | 14095560 | 1366 | 9377 | 11467 | 47.7 |
| B1000/E2 | 旧 | 8200 | 2922725 | 19117568 | 4245160 | 11571 | 9571 | 24850 | 215.5 |
| B1000/E2 | 新 | 17 | 1327409 | 13509632 | 4235932 | 6394 | 9558 | 20667 | 84.4 |
| B5000/E2 | 新 | 17 | 6593989 | 30369280 | 12318624 | 26394 | 9558 | 56667 | 233.9 |
| B10000/E2 | 新 | 17 | 13181851 | 51383808 | 21925616 | 51394 | 9558 | 101667 | 399.4 |

工厂分支直接统计生成文件中的赋值。AOT 三张表是整个工程的 IL2CPP 注册数据。固定布局的 E2 在 1,000、5,000 和 10,000 类时都有 9,409 项泛型方法函数，Procedure 的目标引用加 float 定义数均为 1，Layout 函数定义数为 2。生成的 C++ 定义数与链接器最终保留的函数数可能不同。源码另含具体声明、字段操作和 AOT 根。未导出组只把标记换成中性属性，仍用 link.xml 保留整个 Assembly-CSharp，允许反射。导出万类的 DLL 增加 10.71 MiB，元数据增加 2.02 MiB。

旧版固定万类已生成 5,440,504 B 签名源码，编译器单进程私有提交量超过 135 GiB，内存接近耗尽时停止了该编译进程。没有旧版万类可执行文件或计时。后续规模构建用 Windows Job 限制单进程 12 GiB、整个进程树 20 GiB。新版固定万类构建单进程与进程树峰值分别为 5.92 和 7.29 GiB。构建秒数取 Unity Build 调用，包括编译和链接，机器存在并发负载，仅供排查量级。生成发生在自动化流程内部，没有独立计时。

混合万类的第一次编译在 TypeDefinitionsWriter.WriteIntAsUShort 失败。固定同一份 Types.cs 和 80,004 个匿名函数后，让生成器按字段读写及构造的匿名函数数量拆分包含类型。复验生成两个独立子树，Editor 和 Player 的三种触达率全部通过。单进程与进程树峰值分别为 8.56 和 10.01 GiB。混合万类仍需 49.00 MiB 的 GameAssembly.dll。

## 运行内存和首次触达

E2，每个触达率使用独立进程，单元格为中位数。0% 取空环境，5% 和 100% 取扩展到目标类型数后的读数。重开是在触达 100%、退出第一个 LuaEnv 后创建新环境并重新触达第一个类型。Lua 和进程私有量取 100% 时的读数。

| 组别 | 主机 | 每档次数 | 0% 托管 MiB | 5% 托管 MiB | 100% 托管 MiB | 重开托管 MiB | Lua MiB | 进程私有 MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A1000 | player | 2 | 0.47 | 1.16 | 13.55 | 9.29 | 6.06 | 161.21 |
| A1000 | editor | 2 | 3.81 | 4.35 | 15.46 | 13.89 | 6.09 | 494.91 |
| A5000 | player | 2 | 0.47 | 3.86 | 66.19 | 45.42 | 30.63 | 329.68 |
| A5000 | editor | 2 | 3.83 | 6.59 | 61.37 | 45.90 | 30.67 | 706.59 |
| A10000 | player | 3 | 0.47 | 7.27 | 136.92 | 96.88 | 61.55 | 544.05 |
| A10000 | editor | 3 | 3.58 | 9.76 | 119.21 | 118.48 | 61.54 | 954.22 |
| Actrl10000 | player | 2 | 0.47 | 6.32 | 118.90 | 48.56 | 61.55 | 390.53 |
| B1000 | player | 2 | 0.47 | 1.32 | 15.58 | 10.97 | 6.29 | 185.56 |
| B1000 | editor | 2 | 3.81 | 4.47 | 16.51 | 15.69 | 6.31 | 517.29 |
| B5000 | player | 2 | 0.47 | 4.60 | 76.96 | 77.00 | 31.73 | 388.63 |
| B5000 | editor | 2 | 3.82 | 7.30 | 70.49 | 66.38 | 31.76 | 820.93 |
| B10000 | player | 2 | 0.47 | 8.09 | 150.73 | 105.08 | 63.72 | 649.90 |
| B10000 | editor | 2 | 3.82 | 10.44 | 132.25 | 124.42 | 63.69 | 1199.03 |

托管为收集后的 GC.GetTotalMemory，Lua 取虚拟机报告的 KiB，私有量取 Win64 PrivateUsage。三者有重叠。收集和标记开销在阶段计时之外。重开后仍可有共享元数据和缓存存活，单次重开无法证明长期泄漏或完全回收。没有单独的原生分配器归因。JSON 记录进程总时间、空环境、首次构造、首读、首调、扩展、预热、重复、关闭和重开的最小值、中位数、最大值。计数器记录极值，-1 表示该入口不提供计数。进程总时间含启动、回放和退出。

## 两个上游对照

1,000 个固定布局类，触达 100%，每个主机每组 2 个进程。三组都使用同样的业务方法、断言和循环。xLua 为腾讯 v2.1.16 逐类型生成，原版 ZLua 为 53c47d0，Player 使用 Lua 5.3.5 和原包的 FAST_METATABLE 配置，Editor 用随包 lua53.dll。ZLua 通过 LuaAppDomain、模块加载和 CSharp 类型查找适配，采样止于热循环，未模拟 LuaEnv.Dispose。源码、导出策略、插件和托管/原生的职责均有差异。各组都有全保留的业务程序集。

| 主机 | 实现 | 首个对象 ms | 后续触达 ms | 热调用 ns | 托管 MiB | Lua MiB | 进程私有 MiB | DLL MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| player | xLua | 0.119 | 30.428 | 63.37 | 1.16 | 4.17 | 140.06 | 21.47 |
| player | ZLua | 0.069 | 25.908 | 32.39 | 0.28 | 5.48 | 143.49 | 8.63 |
| player | XZLua E2 | 0.965 | 105.612 | 101.92 | 13.55 | 6.06 | 161.21 | 10.23 |
| editor | xLua | 1.382 | 767.839 | 79.84 | 8.81 | 4.17 | 516.23 | 21.47 |
| editor | ZLua | 16.627 | 9948.815 | 208.60 | 39.85 | 5.39 | 577.55 | 8.63 |
| editor | XZLua E2 | 8.453 | 851.927 | 241.41 | 15.46 | 6.09 | 494.91 | 10.23 |

这个跨类型负载与下方 60 个固定场景的权重不同。E2 Player 的后续触达和热循环耗时都高于两个原版。Editor 的结果还包括各框架不同的类型解析和首次编译成本。

## 自动生成、行为与 60 项

四包在 Editor 和 Player 下验证同一生成清单。每包在干净 Editor、首次和再次 Play、Win64 Player 上分别跑主线程与协程，逐组 273 项。E2 额外检查字段改名恢复和短字符串缓存碰撞。首次改名验证因 Unity 的 MovedFromExtractor 中断，使用同一包在新的干净工程重跑通过。差分测试覆盖每个主机的两个独立环境、冷热调用、数值与重载、错误接收者、虚调用、引用和事件释放。四包乘两端，每端 809 条观测，合计 6,472 条。生成物、真实执行路径、缺少行或重复行都参与验收。

[逐项倍数](Scale60-before-upm.csv)以相同主机的 xLua 为 1.000×，数值越大越快。每组每端三个新进程，按轮次反转顺序，使用 GC60 的相同操作体，分配采样区间外计时。每进程每项五批取中位数，再取进程中位数。速度为基准耗时除以被测耗时，综合为 60 项几何平均，胜出数按未舍入值计算。

| 主机 | 版本 | 综合 | 快于 xLua | 分配计数全零 | 非零项编号 |
| --- | --- | ---: | ---: | ---: | --- |
| player | xLua | 1.000× | 基准 | 49/60 | #19、#25、#26、#44、#46、#47、#48、#49、#52、#53、#60 |
| player | D | 0.896× | 20/60 | 56/60 | #26、#27、#47、#56 |
| player | D+ | 2.551× | 60/60 | 57/60 | #11、#26、#47 |
| player | E1 | 5.816× | 60/60 | 60/60 | 无 |
| player | E2 | 15.995× | 60/60 | 58/60 | #26、#47 |
| editor | xLua | 1.000× | 基准 | 50/60 | #19、#25、#44、#46、#47、#48、#49、#52、#53、#60 |
| editor | D | 0.807× | 13/60 | 56/60 | #26、#27、#47、#56 |
| editor | D+ | 1.047× | 23/60 | 57/60 | #26、#27、#47 |
| editor | E1 | 1.213× | 25/60 | 57/60 | #26、#27、#47 |
| editor | E2 | 1.489× | 26/60 | 57/60 | #26、#27、#47 |

Editor 按 GC.Alloc 事件计数，Release Player 按分配字节计数增量，可能包括其他线程。全零要求三轮的全部采样批次都为零。该统计无法证明进程长期零分配。每轮还校验 GC60 的正负对照及栈、引用留存。D+ 的 #11 在 15 个 Player 采样批次中有一次记录到 368 B，其余 14 批为零。D+ 和 E2 的 #26、#47 也有非零批次。保留这些读数，未在 Release 下进一步归因。此次是补充测量，未复跑含 C0/C1/C2 的[八轮预算](Bench60.md)、持续 GC 压测、Development、High 裁剪、移动设备或 20,000 类。历史预算和已知向量别名边界保持原状。

## 复现

按 [README](../README.md) 配置 `$unity`、Unity 工具链和官方测试源。使用全新目录。构建命令失败时先检查对应日志，避免把上一次的结果计入本轮。

~~~powershell
$run = Join-Path $PWD ('test\scale-' + [guid]::NewGuid().ToString('N'))
$env:TEMP = $env:TMP = $env:TMPDIR = (New-Item -ItemType Directory -Path "$run\tmp" -Force).FullName
function Invoke-XZScaleTool {
    python -B @args
    if ($LASTEXITCODE) { throw 'XZLua test failed' }
}
Invoke-XZScaleTool -m unittest discover -s tools -p 'test_*.py'
Invoke-XZScaleTool tools/autobuild.py bundle --work "$run\package"
$dist = "$run\package\dist"
foreach ($g in 'D','D+','E1','E2') {
    Invoke-XZScaleTool tools/autobuild.py $g --work "$run\package" --unity $unity
    Invoke-XZScaleTool tools/autobuild.py $g --work "$run\package" --unity $unity --play
}
foreach ($flag in '--rename','--collision') {
    Invoke-XZScaleTool tools/autobuild.py E2 --work "$run\package" --unity $unity $flag
}
Invoke-XZScaleTool tools/autobuild.py report --work "$run\package"
Invoke-XZScaleTool tools/parity.py all --work "$run\parity" --dist $dist --unity $unity
foreach ($g in 'A','D','D+','E1','E2','measure') {
    Invoke-XZScaleTool tools/scale_bench.py $g --work "$run\speed" --dist $dist --unity $unity --runs 3
}
foreach ($g in 'A','Z') {
    Invoke-XZScaleTool tools/scale_reference.py $g --work "$run\control" --unity $unity --size 1000 --runs 2
}
foreach ($g in 'D','D+','E1','E2') {
    Invoke-XZScaleTool tools/scale.py $g --work "$run\post\A1000" --unity $unity --dist $dist --size 1000 --runs 2
}
Invoke-XZScaleTool tools/scale.py D --work "$run\post\A100" --unity $unity --dist $dist --size 100
foreach ($n in 5000,10000) {
    Invoke-XZScaleTool tools/scale.py E2 --work "$run\post\A$n" --unity $unity --dist $dist --size $n
}
foreach ($n in 1000,5000,10000) {
    Invoke-XZScaleTool tools/scale.py E2 --work "$run\post\B$n" --unity $unity --dist $dist --size $n --mixed --runs 2
}
Invoke-XZScaleTool tools/scale.py E2 --work "$run\post\Actrl10000" --unity $unity --dist $dist --size 10000 --control --hosts player --runs 2
~~~

如持有旧包，将 `$old` 指向含 validation.json 的旧包目录。这里只重跑两个可比较的旧版规模。历史数据中的其他组、轮次和包摘要以 [scale.json](scale.json) 为准。固定负载与 5,000 类以内的混合负载测于拆分匿名函数前，代码分组只在超过 49,152 个匿名函数时生效。混合万类、双端差分、官方用例及 60 项在拆分后的包上运行。

~~~powershell
foreach ($n in 1000,5000) {
    Invoke-XZScaleTool tools/scale.py E2 --work "$run\base\A$n" --unity $unity --dist $old --size $n --hosts player --runs 2
}
Invoke-XZScaleTool tools/scale_report.py --before "$run\base" --after "$run\post" --reference "$run\control\A\scale.json" "$run\control\Z\scale.json" --out "$run\summary" --interleave 4
~~~
