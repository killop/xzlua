# 0.2.1 共享绑定和 ZLua 对照

Unity 2022.3.62f2，Windows x64，Editor 和 Release IL2CPP。四种 XZLua 模式使用同一份参数匹配与生成器。D 使用腾讯插件，D+ 使用标准 Lua 与共享原生桥，E1 和 E2 分别使用 ZLuaVM 解释器和 JIT。原版 ZLua 独立安装，取自 Code Philosophy 的 1.2.0 提交 [53c47d0](../../baselines/zlua.json)，与 ZXLua 的 ZLuaVM 来源分开。

## 60 项主基准

[xLua 为 1× 的逐项倍数](Scale60.csv) · [每批 GC 最大读数](GC60.csv) · [各项时间和构建摘要](scale60.json)

每种模式每端启动三个进程轮次，逐轮交换顺序。每项先取进程内五批的中位数，再取三轮中位数。速度为同端 xLua 耗时除以目标耗时，汇总取 60 项的几何平均。领先按未舍入的比值大于 1 统计。计时期间不运行其他测试构建。GC 测量与计时分开，Editor 计分配事件，Player 计分配字节。零读数只代表采样区间没有观测到托管分配。

| 模式 | Editor 速度 | 领先 | 零分配读数 | IL2CPP 速度 | 领先 | 零分配读数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| xLua | 1.000× | — | 50 | 1.000× | — | 49 |
| D | 0.902× | 18 | 56 | 0.902× | 17 | 56 |
| D+ | 1.131× | 27 | 57 | 2.525× | 60 | 58 |
| E1 | 1.324× | 30 | 57 | 5.734× | 60 | 60 |
| E2 | 1.610× | 29 | 57 | 15.809× | 60 | 59 |

D+ 与 E1 的最小 Player 优势分别约 2.7% 和 0.8%，小幅领先可能随采样波动。E2 在 Editor 上仍有 31 项低于 xLua。Player E2 仅第 47 项观测到分配，最大 1,680 字节每批。Editor E2 的非零项为 26、27、47。上一版独立运行的 E2 几何平均为 1.588× 和 15.899×。两次使用各自的 xLua 基线，不能把整体小幅波动归因于本次改动。

## 单独检验 11 种调用

[逐项倍数和纳秒](Operations.csv) · [各轮读数](ops.json) · [共同测试体](../../tools/BindingBench.cs)

原版 ZLua 没有 xLua 的 LuaEnv 接口，因此另外使用两者都支持的调用。各端采用同一业务类型、同一 Lua 循环与结果断言，每批 20,000 次，五批中位数，三轮独立进程交替计时。表中耗时包含 Lua 循环和函数调用。A 表示 xLua，Z 表示原版 ZLua，previous 是原有 0.2.0 E2 包，index 是仅改动索引、声明判断和布局去重的中间版本。两个对照都用各自编译过的模块，未混装不同生成协议。该组与 60 项主基准分开统计。

| 场景 | Editor 旧版 → 新版 ns | 加速 | IL2CPP 旧版 → 新版 ns | 加速 |
| --- | ---: | ---: | ---: | ---: |
| 缺省末参数 | 1353.8 → 181.9 | 7.44× | 816.5 → 108.4 | 7.53× |
| 三参数重载 | 1720.0 → 379.7 | 4.53× | 1217.8 → 394.6 | 3.09× |
| 可变尾参数 | 2353.2 → 1093.6 | 2.15× | 1622.9 → 936.3 | 1.73× |

只加索引时，缺省末参数降至 1115.5 和 570.9 ns，另外两项接近旧值。大部分收益来自已选中的方法可以直接复用强类型调用。三种新增负载仍落后于生成专用 Wrap 的 xLua。

- E2 在 Editor 的 11 项都快于原版 ZLua，仍都慢于 xLua。D+ 在结构体回传上比 xLua 快。
- IL2CPP 中，E2 比原版 ZLua 快的四项是字段和属性的读写。方法、缓存方法、数值重载、结构体回传与三项混合参数调用仍落后。D+ 的缓存方法和数值重载比原版 ZLua 快。E2 字段写入也从先前 21.6 ns 变为 24.9 ns，需保留此项对照。
- 以上按完整调用计时。没有证据把差异全部归因于某个 C++ 函数。原版分派依赖其私有类型元数据、调用约定和 IL2CPP 结构，直接引入会产生第二套匹配规则。

## 源码复用和取舍

[锁定的源文件](../../vendor/Code-Philosophy-ZLua) · [重建校验](upstream.json) · [组装规则](../../tools/upstream.py) · [运行时](../../runtime/Binding.cs)

| 设计 | 实际处理 |
| --- | --- |
| 声明识别 | 原样使用 CodeWriter 和 ExtensionMethodUtil。打包时从 ParamsArrayUtil 提取 IsParamsParameter 与展开上限，调整声明可见性。保留原始文件、许可、GUID 和哈希，锁定的片段边界变化会中止组装。 |
| 统计和生命周期 | 保留原有按域、环境、调用帧分开的所有权。方法描述按精确 MethodBase 身份限量缓存，转换器和委托仍属于各自的环境。两个环境并存并关闭其中一个的用例在两端执行。 |
| 分组与单候选 | 继续让单候选绕过排序。大组按最少和最多输入槽建索引。唯一候选仍检查值，重叠候选继续原评分。对可变尾部按上游上限建表，超出 16 槽仍由完整匹配处理。 |
| 共享调用与回退 | 开放委托支持含接收者在内的四个槽位。可选参数使用同一声明的默认值，params 使用原有 GetParams。签名按使用它们的类型组去重。未支持的签名保留反射路径，业务执行后不重试。 |
| 精确调用 | 取出函数后仍检查接收者与参数。缓存方法项单独计时，保留动态查找与同一调用点更换参数类型的回归测试，未新增公开签名语法。 |
| 分配器 | 保留现有有界描述缓存。独立测试了原版结构体载荷池。没有将依赖私有 IL2CPP 钩子的池或常驻元数据分配器放进产品。 |

### 载荷存储实验

[原始数据](payload.csv) · [C++ 测试](../../tools/PayloadBench.cpp) · [构建方法](../../tools/payload_bench.py)

相同 D+ 插件、相同元表和 Lua userdata，比较直接内联与保存原版 ByValPayloadPool 句柄。每帧 512 个值、600 帧，交替十轮，第一轮预热。每个值写入并读回全部字节，核对总和。池端使用未修改的原版头文件和实现。针对不含引用的载荷，测试工程用 malloc/free 模拟固定页，写屏障为空。这个实验只能说明存储方案的成本，不能代表完整 ZLua 或带有托管引用的结构体。

| 大小 | 内联 ns | 池 ns | 内联相对池 | 池峰值 | 排空后保留 | 累计分配页 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 12 B | 37.37 | 43.30 | 1.16× | 16 KiB | 16 KiB | 1 |
| 32 B | 42.09 | 45.81 | 1.09× | 16 KiB | 16 KiB | 1 |
| 64 B | 43.79 | 51.20 | 1.17× | 32 KiB | 16 KiB | 601 |

每批退休前存活 512 个槽，退休后待回收 512 个，排空后两者归零。关闭后保留字节归零。64 B 时池端 Lua 堆较小，但每帧会申请第二页，实测耗时仍高于内联。产品保留现有内联存储。

## 1,000 类型的代码与内存

[本轮规模数据](scale.json) · [原有 UPM 规模曲线](../scale-upm.json)

A1000 和 B1000 分别是固定与混合声明。两端都按 0%、5%、100% 触达，在首次读取、准备调用、重复调用以及重建环境后检查计数。同一组的业务源码和探针摘要与历史对照相同。每种 XZLua 负载跑两轮，原版 ZLua 固定负载跑三轮。两组 XZLua 规模测试存在并行构建与采样，因此这些阶段的时间仅供观察，速度比较使用独立计时的两张表。

| 数据 | 固定布局 | 混合布局 |
| --- | ---: | ---: |
| 生成工厂数，先前 → 本次 | 1 → 1 | 17 → 9 |
| 签名源文件字节，先前 → 本次 | 474111 → 474126 | 1328877 → 1326726 |
| GameAssembly.dll 字节变化 | +16896 | +20992 |
| 元数据字节变化 | +3152 | +3244 |

固定负载下，从空环境至触达 1,000 类型，Editor 私有内存增量的阶段中位数之差为 E2 48.7 MiB、原版 ZLua 72.2 MiB。IL2CPP 分别为 28.9 MiB 和 11.2 MiB。IL2CPP 端原版 ZLua 的元数据方案仍有明显优势。进程私有内存包含多种存储，不能把差额都算到某个分配器。本次没有重跑历史万类型曲线。

## 验收

[构建摘要](builds.json) · [优化开启](parity.json) · [线性匹配和旧回调](linear.json) · [测试方法](../../tools/binding_report.py)

D、D+、E1、E2 在 Editor 与 Win64 IL2CPP 的 8 组输出各含 809 项观测、377 对冷暖对照。关闭索引及使用旧回调方式，或与前一已验收包比较，所有观测摘要均相同。新增的混合参数断言另计，覆盖同槽竞争、错误参数、缺省值、空尾部、跨越索引上限以及失败后栈高度。线性对照仍使用同一强类型执行器，旧版二进制和独立期望值提供额外检查。

UPM 0.2.1 生成协议为 2，升级需重新生成。旧版和本次证据分目录保存。Assets 压缩包与 UPM 的 C# 文件和插件已逐项核对，当前计时使用 UPM。没有据此推断移动平台、High 裁剪或未覆盖项目的兼容性。

[官方互调记录](automatic.json)对应 0.2.1。四模式在干净 Editor、首次 Play、再次 Play 和 Win64 IL2CPP 中逐项核对腾讯 xLua 的 273 个用例，主线程与协程均为 273/273。另将旧协议 E2 基准工程复制迁移到新包，核对旧工程包未变、目标包逐文件等于新分发包。迁移副本只检查了文件和依赖，实际执行使用干净工程。

## 复测入口

从仓库根目录运行。$unity 指向本机 Unity 编辑器，$zlua 指向含锁定提交的 Git 仓库。工具使用新目录以保留每组样本，计时时暂停其他构建。已有二进制对照需要保留原工程，用 --replay 指向包含 ops.json 及对应工程的旧测量目录。下面是只重建当期四组单项对照的步骤。

~~~powershell
$dist = (Resolve-Path 'dist/0.2.1/upm').Path
$run = Join-Path 'test' ('bindings-' + (Get-Date -Format yyyyMMddHHmmss))
foreach ($g in @('A','Z','D+','E2')) {
    python -B tools/binding_bench.py $g --unity $unity --work "$run/calls" --dist $dist --checkout $zlua
    if ($LASTEXITCODE -ne 0) { throw "build failed $g" }
}
python -B tools/binding_bench.py measure --unity $unity --work "$run/calls" --dist $dist
foreach ($g in @('A','D','D+','E1','E2','measure')) {
    python -B tools/scale_bench.py $g --unity $unity --work "$run/bench" --dist $dist --runs 3
    if ($LASTEXITCODE -ne 0) { throw "benchmark failed $g" }
}
python -B tools/payload_bench.py --work "$run/payload" --plugin "$dist/bridge/com.xzlua.runtime/Runtime/Plugins/x86_64/xlua.dll"
python -B tools/parity.py all --unity $unity --work "$run/current" --dist $dist
python -B tools/parity.py all --unity $unity --work "$run/linear" --dist $dist --control
python -B tools/binding_report.py --current "$run/current" --control "$run/linear" --bench "$run/bench" --calls "$run/calls" --dist $dist --out "$run/report"
~~~
