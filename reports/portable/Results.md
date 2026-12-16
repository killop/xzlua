# XZLua 0.2.11 全零分配、D+ 窄余量收口、ARM64 跨平台 ABI 治理与 P99 帧耗时回归

Unity 2022.3.62f2，Win64（Editor Mono 与 Release IL2CPP，Minimal 裁剪）与 Android ARM64 NDK r23b（`23.1.7779620`，API 21）交叉编译与 ELF/AAPCS64 反汇编验证。D 使用腾讯插件，D+ 使用标准 Lua 5.3.5 与共享桥，E1、E2 分别使用 ZLuaVM 解释器、JIT。所有 Unity 进程串行运行。

**三大原生模式（`D+`、`E1`、`E2`）在 IL2CPP Player 上全部达成 60/60 超过 xLua 且 60/60 零托管分配（`GC60`）。** `D+` 彻底消除事件订阅/退订（#26）与事件回调（#27）的零星分配，并把 11 项共同操作里原先最窄的 `packed` 从 `1.046×` 提升至 **`1.0622×`**（11/11 全胜原版 ZLua 1.2.0，最低单项抬升至 `1.0582×`）。面向真机上线，完整补齐 Android/iOS ARM64 跨平台原生层（拆分 AAPCS64 12 字节 `Vector3` HFA 浮点寄存器与 3×`int32` POD12 通用寄存器 ABI，落地一次性的 IL2CPP ABI 启动自检保险丝 `abiMask = 0x1FF`，编译期拦截 iOS JIT），并建立 1,200 帧长跑 P50/P95/P99/P99.9 与 GC 停顿自动化回归——`D+`/`E1`/`E2` 全程 **0 次托管 GC**，`E1` 与 `E2` 的 P99 帧耗时分别降至 **`0.0399 ms`**（比 ZLua 低 **6.9×**、比 xLua 低 **18.4×**）与 **`0.0264 ms`**（比 ZLua 低 **10.5×**、比 xLua 低 **27.8×**）。

## 核心改动与源码边界

对照 [ZLua 1.2.0](../../baselines/zlua.json) 提交 `53c47d025ab8005140623c429771083234f6bfbb`。本次从该提交重放 4 份上游绑定输入，逐份核对四个发行包，实际编译片段的 SHA-256 见[上游校验记录](upstream.json)。

### 1. 第 5 项：`D+` 最终零分配与 `packed` 窄余量收口

- **共享事件路径零字符串分配（[002-signature-plans.patch](../../patches/002-signature-plans.patch)）**：将 `MethodWarpsCache.cs:_GenEventWrap` 中的 `switch (LuaAPI.lua_tostring(L, start_idx + 1))` 替换为 `LuaAPI.xlua_is_eq_str(L, start_idx + 1, "+", 1)` / `"-"`，一处修改同步消除 Editor Mono 与 IL2CPP Player（`D`、`D+`、`E1`、`E2`）上 #26（2,000 次/批）与 #27 的事件操作符托管字符串分配，不引入任何 Mono/IL2CPP 语义分叉。
- **标准 Lua 5.3.5 无上值闭包缓存修复（[native.py](../../tools/native.py)）**：定位到 `D+` 在 #26 首轮偶发 `928–2,272 B` 分配的根因为 Lua 5.3.5 `lvm.c:pushclosure` 在增量 GC 将 `Proto *p` 标黑时跳过 `p->cache = ncl`，导致无上值事件回调每次重建闭包并触发重复代理注册。在 `standard_dispatch()` 中仅针对 `p->sizeupvalues == 0` 的无状态闭包通过 `luaC_objbarrier(L, p, ncl)` 安全回填 `p->cache`，保持 GC 三色不变式且不改动任何字节码。
- **内联特化 `packedAccessFast` 与快速记录推入（[standard_dispatch.inl](../../native/standard_dispatch.inl)、[userdata.inl](../../native/userdata.inl)、[records.h](../../native/records.h)）**：在 `tryMemberFast<Write, DirectDest>` 内直接特化已注册 `CopyByValue` 结构体字段读写，消除跨翻译单元调用与临时 `ZLuaICSlot` 构造；新增 `xzlua_push_record` 直接挂接已缓存 `record->mt`，省去重复 `luaH_getint`。
- **潜伏 `WrapPusher` 懒初始化修复（[004-native-layout.patch](../../patches/004-native-layout.patch)）**：在 1,200 帧 ECS 探针中发现若首次通过原生路径读取 `List<Vector3>[0]` 早于 `PushUnityEngineVector3`，会导致 `UnityEngineVector3_TypeID == -1`。在 `LuaWrapPusher.tpl.txt` 的 `Get()` / `Update()` 补齐懒初始化与 `BindRecord`，一并消除该边界缺陷。

### 2. 第 6 项：Android/iOS ARM64 跨平台移植、IL2CPP ABI 自检保险丝与 P99 回归

- **去 Win32 化与 POSIX 传输层（[platform.h](../../native/platform.h)、[posix_usocket.c](../../native/posix_usocket.c)、[host.cpp](../../native/host.cpp)、[layout.cpp](../../native/layout.cpp)）**：移除全部 `<windows.h>` 与 Win32 API 依赖（`MultiByteToWideChar` 替换为严格 RFC-3629 UTF-8 校验器）；通过 `XZRuntimeModule` 统一解析 Win64 `GameAssembly.dll`、Android `dlopen("libil2cpp.so", RTLD_NOLOAD | RTLD_LAZY)` / `RTLD_DEFAULT`、iOS `RTLD_DEFAULT`；提供独立 POSIX BSD Socket 传输层支持 Android/iOS LuaSocket（不改动 `native/xlua/*` 冻结基线）；iOS 编译期强制校验 `ZLUA_VM_NATIVE_JIT=0`。
- **AAPCS64 12 字节结构体 ABI 拆分（[host.cpp](../../native/host.cpp)、[layout.cpp](../../native/layout.cpp)、[Layout.cs](../../native/Layout.cs)）**：在 Win64 MSVC 上 12 字节结构体统一走隐式指针与隐式 `sret`，而在 ARM64 AAPCS64 下，3×`float`（`Vector3`、`Bench.Vec3`）按 HFA 走浮点寄存器 `s0–s2`，3×`int32`（`Payload`、`AbiPod12`）按复合值走通用寄存器 `x0–x2`。运行时根据 IL2CPP 字段元数据区分 `XZ_ABI_FLOAT3` 与 `XZ_ABI_POD12`，在 `host.cpp` 分别通过 `XZVector` 与 `XZPod12` 签名派发。
- **一次性 IL2CPP ABI 启动自检保险丝（[ScalarHost.cs](../../native/ScalarHost.cs)、[layout.cpp](../../native/layout.cpp)、[host.cpp](../../native/host.cpp)）**：每进程启动时通过 `[Preserve]` 探测类型 `AbiProbeTarget` 与 `AbiPod12` 执行 `xzlua_probe_abi` + `xzlua_probe_invoke`，依次验证 7 项必需 ABI 位（`0x7F`：核心导出符号、类/类型查询、字段偏移 `Magic == 0x13572468`、数组头与长度 `{11,22,33}`、`MethodInfo` 偏移 0 调用 `Add(19,23)==42`、`Vector3` HFA `StepVec((1,2,3))==(2,4,6)`、`Pod12` `StepPod((3,5,7))==(4,7,10)`）及 2 项状态位（`0x80` 原生对象槽池、`0x100` 原生类型发现，全通过为 `0x1FF = 511`）。若未来升级 Unity 6 / IL2CPP 新版本导致任意一项 ABI 漂移，自动熔断并安全降级回退到 C# 共享路径，绝不越界或静默脏数据。
- **跨平台 C# 绑定宏与动态库名统一（[ScalarHost.cs](../../native/ScalarHost.cs)、[Layout.cs](../../native/Layout.cs)、[VMCalls.cs](../../native/VMCalls.cs)、[MethodCatalog.cs](../../runtime/MethodCatalog.cs)、[SignatureGenerator.cs](../../runtime/Editor/SignatureGenerator.cs)）**：引入 `XZNativeLib.Name`（iOS/tvOS/WebGL/Switch 为 `"__Internal"`，其余为 `"xlua"`），条件编译扩展至 `UNITY_STANDALONE_WIN || UNITY_ANDROID || UNITY_IOS`，`MethodCatalog.Player` 分别映射 `GameAssembly` / `libil2cpp` / `__Internal`。

## Android ARM64 交叉编译与 AAPCS64 反汇编验证

[校验报告](arm64.json) · [校验脚本](../../tools/arm64_verify.py) · [交付产物](../../dist/0.2.11/android-arm64/)

使用 Android NDK `23.1.7779620`（`--target=aarch64-linux-android21`，`-Wl,--gc-sections -Wl,--exclude-libs,ALL -static-libstdc++`，`llvm-strip --strip-unneeded`）编译全部三种原生库，并以 `llvm-readelf` + `llvm-objdump` 离线检验 ELF64 AArch64 头、动态依赖、11 项核心导出符号、零未解析 Lua/xLua/IL2CPP 符号、iOS JIT 编译拦截，以及 `xzlua_probe_invoke` 的机器码寄存器分配（HFA 走 `s0–s2` + `fcmp`，POD12 走 `x0–x2`）。

| 引擎 | 产物 | Strip 后体积 | 动态符号数 | `DT_NEEDED` | HFA (`s0–s2`) | POD12 (`x0–x2`) |
|---|---|---:|---:|---|:---:|:---:|
| `D+` (`bridge`) | `bridge/libxlua.so` | 605,336 B (591.1 KiB) | 526 | `libc.so`, `libdl.so`, `libm.so` | 通过 | 通过 |
| `E1` (`aot`) | `aot/libxlua.so` | 655,304 B (640.0 KiB) | 575 | `libc.so`, `libdl.so`, `libm.so` | 通过 | 通过 |
| `E2` (`jit`) | `jit/libxlua.so` | 740,600 B (723.2 KiB) | 625 | `libc.so`, `libdl.so`, `libm.so` | 通过 | 通过 |

iOS ARM64 构建入口同时验证了 `--target ios-arm64 --jit` 立即抛出错误拦截（`iosJitGuardRejected: true`）。

## 1,200 帧长跑 P50 / P95 / P99 / P99.9 与 GC 停顿回归

[逐轮原始数据](frametime.json) · [汇总表](frametime.csv) · [探针脚本](../../tools/frametime.py)

负载模拟真实游戏主循环：每帧更新 500 实体 ECS `Vector3` 坐标/速度（数组与 `List<Vector3>`）、100 轮 RPG 伤害与重载/字典加成、触发事件监听器、每 200 帧突发生成并释放 200 个 C# 对象，并执行 `collectgarbage('step', 4)` 与 `LuaEnv.Tick()`。先预热 120 帧，再连续采样 1,200 帧；五档三轮交替执行取中位数，五档最终校验和精确一致（`checksum = 613225800`，`waves = 1320`）。

| 引擎 | P50 (ms) | P95 (ms) | P99 (ms) | P99.9 (ms) | Max (ms) | 稳态帧分配上限 | 托管 GC 次数 | GC 最大停顿 (ms) | Lua 堆区间 (KiB) | ABI 自检掩码 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 0.5211 | 0.6047 | 0.7337 | 1.0345 | 1.1881 | 4,800 B | 46 | 1.0233 | 102–282 | — |
| ZLua 1.2.0 (`Z`) | 0.1661 | 0.2264 | 0.2767 | 0.3669 | 0.4207 | 4,800 B | 84 | 0.4207 | 106–329 | — |
| **0.2.11 `D+`** | **0.1397** | 0.2662 | 0.3232 | 0.5883 | 0.6546 | **0 B** | **0** | **0.0000** | 264–541 | `0x1FF` (511) |
| **0.2.11 `E1`** | **0.0205** | **0.0331** | **0.0399** | **0.0804** | **0.0865** | 64 B | **0** | **0.0000** | 140–179 | `0x1FF` (511) |
| **0.2.11 `E2`** | **0.0109** | **0.0128** | **0.0264** | **0.0648** | **0.0785** | 64 B | **0** | **0.0000** | 140–179 | `0x1FF` (511) |

说明：`A` 与 `Z` 在稳态帧中每帧持续产生 `4,800 B` 托管分配（1,200 帧累计 `5.73 MB`），导致分别触发 `46` 次与 `84` 次托管 GC 停顿；`D+` 稳态帧全程 `0 B` 分配、托管 GC `0` 次，P50 低于 `Z` 与 `A`，长尾（P99 `0.3232 ms`）来自标准 Lua 5.3.5 对打包 `Vector3` 临时 userdata 的增量步进回收；`E1` 与 `E2` 通过内联 `zvec3` 彻底消除 Lua 侧 `Vector3` 分配，P99 分别降至 ZLua 的 `1/6.9` 与 `1/10.5`，P99.9 降至 `0.0804 ms` 与 `0.0648 ms`，且无任何托管 GC 停顿。

## 60 项 xLua 兼容调用

[xLua 为 1× 的逐项数据](Scale60.csv) · [每批分配最大值](GC60.csv) · [逐批原始分配](batches.json) · [计时与构建](scale60.json)

每项耗时取五批中位数，再取三轮进程中位数，对 60 项未舍入倍数取几何平均。零分配要求三轮所有批次均为零。

| 模式 | IL2CPP 均值 | 达标 | 最低单项 | IL2CPP 零分配 | Editor 均值 | 达标 | Editor 零分配 |
|---|---:|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 1.000× | 60 | 1.000× | 49/60 | 1.000× | 60 | 49/60 |
| `D` | 0.896× | 20 | 0.463× | 58/60 | 0.823× | 15 | 59/60 |
| **`D+`** | **2.835×** | **60/60** | **1.017×** | **60/60** | 1.038× | 23 | **60/60** |
| **`E1`** | **5.732×** | **60/60** | **1.073×** | **60/60** | 1.197× | 26 | 59/60 |
| **`E2`** | **15.870×** | **60/60** | **1.062×** | **60/60** | 1.449× | 25 | **60/60** |

相比 0.2.10：IL2CPP Player 上 `D+` 由 `59/60` 推进至 **`60/60` 全零分配**，三大原生模式全员达成 60/60 提速 + 60/60 零分配；Editor Mono 上 `D+`、`E2` 由 `58/60` 推进至 **`60/60` 全零分配**，`D` 由 `57/60` 推进至 `59/60`。

## 11 项共同操作

[原版 ZLua 为 1×](vs-Z.csv) · [xLua 为 1×](vs-A.csv) · [各轮耗时](ops.json)

同轮轮换运行原版 ZLua 1.2.0、xLua 2.1.16、XZLua 0.2.11 `D+` 与 `E2`。每批 20,000 次，每个进程五批取中位数，Player 10 轮、Editor 5 轮，开启 `--require-zlua D+ E2`。

| 候选 vs 基准 | IL2CPP 均值 | 达标 | 最低单项 | `packed` 单项 | Editor 均值 | 达标 | 最低单项 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `D+` vs ZLua | **1.331×** | **11/11** | **1.0582×** (`property`) | **1.0622×** | **2.383×** | **11/11** | 1.0938× (`setProperty`) |
| `E2` vs ZLua | **1.679×** | **11/11** | **1.1715×** (`cached`) | **1.4230×** | **2.205×** | **11/11** | 1.0553× (`setProperty`) |
| `D+` vs xLua | **2.095×** | **11/11** | 1.5775× (`cached`) | 2.1617× | 0.582× | 1/11 | 0.3855× (`params`) |
| `E2` vs xLua | **2.643×** | **11/11** | 1.5345× (`cached`) | 2.8962× | 0.539× | 0/11 | 0.3611× (`ranked`) |

## 千类型资源、冷启动与托管堆回归

[D3D11 对照](comparison.json) · [代码段与文件体积](sizes.json) · [无图形千类型计时](scale.json) · [分阶段托管堆](after.json)

在引入 ABI 自检探针与跨平台支持后，0.2.10 的内存、包体与冷启动优势完整保留：

| 指标（千类型 D3D11，MiB） | 0.2.10 `D+` | 0.2.11 `D+` | ZLua 1.2.0 | xLua 2.1.16 |
|---|---:|---:|---:|---:|
| 托管堆增量 | 0.000 | **0.000** | 0.000 | 0.289 |
| 私有提交增量 | 3.387 | **3.391** | 11.449 | 5.922 |
| Lua 堆增量 | 1.958 | **1.958** | 5.455 | 4.087 |
| 工作集峰值 | 98.891 | **98.961** | 108.918 | 118.598 |
| 进程提交峰值 | 219.336 | **219.793** | 229.363 | 224.234 |
| 完整 Player | 48.389 | **48.399** | 48.188 | 63.776 |
| `GameAssembly.dll` | 8.371 | **8.377** | 8.629 | 21.472 |
| 二进制代码段合计 | 5.647 | **5.653** | 5.615 | 16.848 |

- **无图形千类型计时（三进程中位数）**：`one = 0.005 ms`，`spread = 6.165 ms`（较 0.2.10 `6.262 ms` 更稳，较 ZLua ~`23.8 ms` 快 `3.9×`），`warm = 0.228 ms`，`repeat = 0.226 ms`；AOT 统计与 0.2.10 完全一致（`GenericInstTable = 1,154`，`layoutDefinitions = 0`）。
- **分阶段托管堆（三进程中位数）**：仅查找 1,000 类 `0 KiB`；逐类调用 `4 KiB`；持有 50,000 实例 `1,564 KiB`（物理下限，与 ZLua 相等）；释放回落 `settled` 托管 `8 KiB`、私有提交增量 `7,188 KiB`（低于 ZLua 的 `16,308 KiB` 超过一半）；显式反射全部成员 `1,472 KiB`。

## 正确性与契约验证

- [四模式 × 两宿主](parity.json) 各 809 项观测，与 0.2.10 逐项完全一致（0 差异），所有 8 宿主 `storageEnvironments == 2`。
- [类型名与环境隔离](registration.json) 验证 12 种类型键、跨命名空间同名类、只读实例字段、嵌套类型与双 `LuaEnv`，`D+` 与 `A` 双端均为 `registration-ok|12|20`。
- [常规生命周期](lifetime-D+.json)、[Player 跨帧审计](audit-D+.json)与 [Editor 跨帧审计](editor-D+.json) 验证全部 18 轮释放后 `weak[3] == 0`，跨帧 `post2` 残留计划与所有者均为 `(0, [])`。
- [打包摘要](builds.json) 校验 UPM、Assets 与 Android ARM64 交付物一致性；[离线回归](../../tools/test_portable.py) 核对发布链、上游重放、60/60 零分配、ARM64 ELF/AAPCS64、ABI 自检与 1,200 帧 P99 指标。

## 复验命令

在 `D:\workspace\xzlua` 根目录设置 `$unity` 为 Unity.exe 路径，所有临时目录与工作目录置于 `D:\workspace\xzlua\test\` 下，串行运行：

```powershell
python -B tools/arm64_verify.py --work test/v0211/arm64 --out test/v0211/arm64.json
python -B tools/parity.py all --work test/v0211/parity --unity $unity --dist dist/0.2.11/upm
python -B tools/registration.py D+ --work test/v0211/reg --unity $unity --dist dist/0.2.11/upm
python -B tools/retention.py D+ --work test/v0211/hold --unity $unity --dist dist/0.2.11/upm
python -B tools/scale.py D+ --size 1000 --hosts player --runs 3 --work test/v0211/scale --unity $unity --dist dist/0.2.11/upm
python -B reports/zlua-memory/replay.py --work test/v0211/graphics --xlua test/mem33/types/A --zlua test/source28/original/Z --dplus test/v0211/scale/D+
foreach ($g in 'A','Z','D+','E1','E2','measure') {
    python -B tools/frametime.py $g --work test/v0211/frametime --unity $unity --dist dist/0.2.11/upm --checkout ..\zxlua --rounds 3
    if ($LASTEXITCODE -ne 0) { throw "Failed frametime $g" }
}
foreach ($g in 'A','D','D+','E1','E2','measure') {
    python -B tools/scale_bench.py $g --work test/v0211/bench --unity $unity --dist dist/0.2.11/upm --runs 3
    if ($LASTEXITCODE -ne 0) { throw "Failed scale_bench $g" }
}
foreach ($g in 'A','Z','D+','E2') {
    python -B tools/binding_bench.py $g --work test/v0211/ops --unity $unity --dist dist/0.2.11/upm --checkout ..\zxlua
    if ($LASTEXITCODE -ne 0) { throw "Failed binding_bench $g" }
}
python -B tools/binding_bench.py measure --work test/v0211/ops --unity $unity --dist dist/0.2.11/upm --checkout ..\zxlua --player-runs 10 --editor-runs 5 --require-zlua D+ E2
python -B -m unittest discover -s tools
```
