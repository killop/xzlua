# 共享绑定和双端验收

2026-12-15，Unity 2022.3.62f2，Windows x64。Editor 使用 Mono，Player 使用 IL2CPP Release。速度和分配在同一批带绑定的工程上测量。默认以 xLua v2.1.16 和原生 Win64 插件、启用逐类型生成的工程 A 为 1.000×。

## 本轮结果

[60 项逐行倍数](Scale60.csv) · [耗时及 GC 计数](scale60.json) · [发布包、对照与生命周期](acceptance.json) · [原始差分摘要](parity.json) · [自动生成](automatic.json) · [安装和升级](compatibility.json)

| 模式 | Editor 几何平均 | 胜出 | 零分配事件 | Player 几何平均 | 胜出 | 零托管分配字节 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| xLua | 1.000× | 基准 | 49 | 1.000× | 基准 | 49 |
| D | 0.907× | 20 | 56 | 0.927× | 18 | 56 |
| D+ | 1.100× | 25 | 57 | 2.586× | 60 | 58 |
| E1 | 1.297× | 28 | 57 | 5.844× | 60 | 59 |
| E2 | 1.588× | 27 | 57 | 15.899× | 60 | 60 |

每组每端 3 个新进程，交错串行执行，轮次间反转顺序。每项在预热后计时 5 批，先取进程内中位数再取 3 个进程的中位数。倍数是同一环境基准耗时除以候选耗时。胜出数按未舍入结果统计，分配取采样最大值。Editor 取主线程 GC.Alloc 事件，Player 取累计分配字节增量。不能直接比较这两个数字。

- Player 的三个原生模式本轮逐项胜出。D+ 在订阅退订与轮换字符串有分配，E1 在轮换字符串有分配。E2 的 60 个预热负载这次均为零。前一批 E2 的轮换字符串仍有非零样本，缓存碰撞、冷调用和长时间业务场景另计。
- Editor 有明显的单项差距。D+、E1、E2 在事件订阅、事件触发和短字符串轮换有非零事件。没有添加 Mono 专用数值转换、重载规则或专属生成器。D 继续作为上游插件对照。
- 相对[上一版](scale60-before-upm.json)，三种主力模式的 Editor 综合从 1.047×、1.213×、1.489× 提升到表中水平。E2 Player 的历史综合为 15.995×。两个批次的微小差异不单独归因于代码修改。
- 初次拆分程序集使结构体委托回到泛型查表。第 30 项的 E2 Player 在[修正前](binding-costs.json)为 176.0 ns，现为 77.1 ns，xLua 为 92.7 ns。生成的委托、数组和通用入口现在使用同一份环境级转换器。独立程序集测试执行真实结构体往返，同时校验生成代码直接使用类型化读写器。

## 一致性和所有权

默认和关闭参数索引、改回旧回调 ABI 的对照各跑 4 种模式、2 个主机。每组 809 条观测，包含 131 个显式预期、377 对冷热观测。8 个环境分别与 D Editor 和对应的无优化版本比对，差异为零。附加断言覆盖大型组的同槽评分、越界整数、纯 out 占位、ref、静态冒号调用、错误接收者及异常只执行一次。

四个版本各在无生成文件的 Editor、首次 Play、关闭域重载后重复 Play 和 Player 上跑腾讯官方 273 项。每个阶段都核对主线程和协程的完整用例名单。官方工程生成 12 份 C# 和一份 link.xml，逐业务类型 Wrap 为零。已生成时才直接使用项目模块。没有生成文件的批处理 Editor 仍可走动态入口。

[同一方法的重复绑定](binding-costs.json)按每轮一次正常调用和八次 `xlua.tofunction` 测量。每次拿到独立的 Lua 闭包，同一环境内后七次复用已建立的固定槽。对照来自旧 Assets 自动生成包，最终版增加了独立闭包断言，次数采用 16 轮固定类型集的中位数。记录冷调用耗时与内存见 acceptance.json，构建期间的探针耗时只作诊断。

| E2 指标 | 对照 | 最终 |
| --- | ---: | ---: |
| 新建候选 | 9 | 2 |
| 重复分析 | 9 | 0 |
| Editor 分配事件 | 308 | 32 |
| Player 托管分配字节 | 23,856 | 3,744 |
| Player 每轮被跟踪的方法绑定 | 117 | 110 |

- 方法描述按引用身份共享，最多 1,024 项。初次未命中仍要分析。测试先创建两个环境，再逐个创建和关闭 16 个，分别复用或扩大类型集。所有原生布局仓库关闭后计数归零，待释放队列为零。D 使用上游二进制，原生指标记为 -1。E1/E2 的这个 Editor 场景没有创建原生仓库。Player 同时最多两个，E2 单个环境测得布局存储下界 14,000 字节，未计入容器空闲块、字符串和机器码。不能和 Lua 堆、托管堆或进程私有内存相加。
- 最终包固定类型集的 E2 Player 有一次在最后一次强制 GC 后仍观测到 1 个存活对象，方法绑定为 0。额外的[每模式三次 Player 扩展类型复测](lifetime-repeat.json)中，E1 有一次为 2 个对象和 110 个方法绑定，E2 有一次为 1 个对象。没有观察到逐轮单调增长。弱引用快照无法确认残留的根因，不能据此保证长期无泄漏。独立 Editor 测试还确认外部持有回调时 Dispose 会拒绝关域，原回调仍可用。
- 参数索引按 12 个重载实测，索引载荷为 14 字节。交替运行三个新进程，双参数大组在 D Player 从 131.7 降到 105.7 ns，在 E2 Editor 从 201.9 降到 168.9 ns。E2 Player 已缓存的方法没有同等收益，实测 18.7 至 24.9 ns，单候选也有同向波动。没有为小组扩展索引。保留原有调用帧和结构体分配机制，无新增进程级对象池或逐类型 C++ 生成器。

## 规模和发布

[规模样本](scale-upm.json)覆盖 0%、5%、100% 类型触达，每端每组两个进程。首个 type 阶段包含构造，spread 每个类型触达 Move0 和 Value，不代表调用了所有成员。每行报告 E2 的编译结果。A、B 是两种类型布局，与性能表的 xLua 基准名无关。

| 类型数 | 固定布局工厂 | 混合布局工厂 | 固定布局签名字节 | 混合布局签名字节 |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 1 | 17 | 49,827 | 140,493 |
| 1,000 | 1 | 17 | 474,111 | 1,328,877 |
| 5,000 | 1 | 17 | 2,344,691 | 6,595,457 |
| 10,000 | 1 | 17 | 4,687,395 | 13,399,683 |

从 100 到 10,000 个类型，IL2CPP 对引用接收者和 float 参数的目标 Procedure 始终只有一份通用定义。生成索引仍随类型数增长。规模曲线来自结构体委托修正前的 UPM 构建，另用最终发布包复测了两组万类型负载，见[最终包万类复验](scale-release.json)。同一套运行时按需绑定，首次触达没有全量建立方法、字段或事件。

最终 E2 包在 10,000 类全部触达时的中位数如下。热调用包含 Lua 循环，按 10,000 次调用平摊。两个规模工程在构建和采样期间可能相互影响，耗时仅用于判断数量级。首次触达所有类型的成本仍显著，不宜把整批预热塞进一帧。

| 布局 | 主机 | 建环境 ms | 首次构造 ms | 其余类型触达 ms | 热调用 ns | 托管存活 MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 固定 | Editor | 30.28 | 8.99 | 6,733.54 | 143.73 | 119.22 |
| 固定 | Player | 5.42 | 2.58 | 1,372.39 | 92.88 | 132.70 |
| 混合 | Editor | 27.52 | 14.10 | 7,585.24 | 144.59 | 132.57 |
| 混合 | Player | 4.89 | 4.37 | 1,706.26 | 93.02 | 146.51 |

[安装与升级说明](../docs/upm.md)列出了包布局与来源。D 和 E2 额外比较了 Assets、当前 UPM 和升级候选，每组的 809 条观测和生成标识相同。原版及候选上游也各自通过官方互调。E2 用同一业务工程完成了原版迁移、候选 tgz 安装、回滚到原目录版本。D 的独立生成程序集及 E2 的混合程序集另跑 High 裁剪。GenPath 迁移、手工修改冲突、清理保留手写文件、字段改名恢复和字符串碰撞均有独立检查。候选未晋级，未验证移动平台、其他 Unity 版本或真实项目长时间热更新。

## 复现

先按 [UPM 说明](../docs/upm.md)设好 `$run` 和 `$dist`，指定 Unity 的 `$unity` 及含官方用例的 `$xlua`。计时时不要并行构建。

~~~powershell
function Invoke-XZBindingTest {
    python -B -X utf8 @args
    if ($LASTEXITCODE) { throw "failed $args" }
}
foreach ($g in 'D','D+','E1','E2') {
    Invoke-XZBindingTest tools/autobuild.py $g --unity $unity --work "$run/release" --upstream $xlua
    Invoke-XZBindingTest tools/autobuild.py $g --unity $unity --work "$run/release" --upstream $xlua --play
    Invoke-XZBindingTest tools/lifetime.py $g --dist $dist --work "$run/life" --unity $unity
}
Invoke-XZBindingTest tools/autobuild.py report --work "$run/release" --upstream $xlua
Invoke-XZBindingTest tools/parity.py all --dist $dist --work "$run/parity" --unity $unity
Invoke-XZBindingTest tools/parity.py all --dist $dist --work "$run/control" --unity $unity --control
foreach ($g in 'A','D','D+','E1','E2','measure') {
    Invoke-XZBindingTest tools/scale_bench.py $g --dist $dist --work "$run/speed" --unity $unity --runs 3
}
Invoke-XZBindingTest tools/acceptance.py --dist $dist --automatic "$run/release/automatic.json" --parity "$run/parity/parity.json" --control "$run/control/parity.json" --life "$run/life" --timing "$run/speed/timings.json" --out "$run/acceptance.json"
foreach ($n in 100,1000,5000,10000) {
    Invoke-XZBindingTest tools/scale.py E2 --dist $dist --work "$run/A$n" --size $n --unity $unity --runs 2
    Invoke-XZBindingTest tools/scale.py E2 --dist $dist --work "$run/B$n" --size $n --mixed --unity $unity --runs 2
}
Invoke-XZBindingTest tools/upm_check.py E2 --ownership --dist $dist --work "$run/ownership" --unity $unity
Invoke-XZBindingTest tools/upm_check.py D --mode asmdef --packed --high --dist $dist --work "$run/game" --unity $unity
Invoke-XZBindingTest tools/upm_check.py E2 --mode mixed --high --dist $dist --work "$run/game" --unity $unity
~~~
