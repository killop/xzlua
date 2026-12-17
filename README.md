# XZLua

**面向 Unity 的高性能、低内存、零逐类型 Wrap 膨胀的 xLua 兼容运行时（当前统一包版本 `0.2.20` · `com.funplus.xzlua`）。**

XZLua 保留腾讯 [xLua v2.1.16](vendor/Tencent-xLua)（`e961a93675468fb402acbe34e42d4f559c89fc46`）的 `LuaEnv`、`ObjectTranslator`、`LuaCallCSharp` / `CSharpCallLua` / `GCOptimize` 编程接口与业务语义，将 **`D+` / `E1` / `E2` 三档原生引擎统一封装为单个 Unity Package（[`dist/0.2.20/com.funplus.xzlua`](dist/0.2.20/com.funplus.xzlua)）**，支持在 Unity **`Project Settings → XZLua`** 中通过 UI 一键切换引擎并在打包期自动同步与校验。

> **完整逐项数据、测试方法、复现脚本与全版本历史见：[BENCHMARK.md](BENCHMARK.md) · [0.2.13 性能实测报告](reports/aligned/Results.md) · [0.2.20 单包三引擎真机切换与架构加固验证](reports/package/switch_verification.json)**

---

## 核心特性

- **Editor Mono 与 IL2CPP 一套共享绑定**：消除双端维护两套语义的风险。8 宿主 × 809 项差分契约测试 **0 差异**，通过腾讯 xLua **273 项**官方互调测试（主线程 + 协程）。
- **零逐类型 Wrap 代码膨胀**：千类型业务工程仅生成 **6 个共享 `.cs` 文件（`379.7 KB`）**（原版 xLua 为 1,005 个文件 / `21.44 MB`），`GameAssembly.dll` 相比 xLua 缩减 **61.0%**，甚至小于原版 ZLua 1.2.0；首次进入 Play Mode 与构建自动生成绑定，无需手动 Generate Code。
- **全面零分配与极低长跑 P99**：`D+` / `E1` / `E2` 在 IL2CPP Player 与 Editor Mono 上全部达成 **60/60 零托管分配**；1,200 帧游戏主循环长跑全部达成 **稳态严格 `0 B` 分配、0 次托管 GC 停顿**。
- **速度与内存全面领先**：IL2CPP Player 上 60 项 xLua 兼容基准全部 **60/60 胜出**（`2.77×` / `5.61×` / `15.46×`）；11 项共同绑定操作双端 **11/11 全胜原版 ZLua 1.2.0**；千类型 D3D11 实机 Private 内存增量比 ZLua 节省 **66%–72%**。
- **生产级安全护栏**：
  - **院内 C++ 异常蹦床与 IL2CPP ABI 惰性自检**（`abiMask = 0x7FF` / `2047`）：[XZLuaIl2CppGuard.cpp](native/XZLuaIl2CppGuard.cpp) 随 `ENABLE_IL2CPP` 直接编入 `GameAssembly` / `libil2cpp` 自身 DSO（Standalone Mono 通过 `SetIncludeInBuildDelegate` 自动排除），彻底消除跨动态库 C++ 异常展开与静态 `libstdc++` RTTI 分裂；仅在启用原生快路径时首次双检锁实测符号、字段偏移、数组头、12B 齐次结构白名单、Win64/AAPCS64/SysV 调用约定与院内异常蹦床；对象池槽位采用页内 O(1) 反指针 + 4 阶段无重入原子发布与零分配长 FQN OOM 回滚（`clearRegistryEntryZeroAlloc`），兼容 `xlua.private_accessible` / `xlua.hotfix` 与多 asmdef 工程。
  - **三引擎默认严守 xLua 标准语义**：`D+` / `E1` / `E2` 全部默认采用原版 xLua 装箱 `Vector2`/`Vector3` 语义（`v:Normalize()`、`v:Set()`、`v:Scale()`、`a = v` 别名、`ref Vector3` 与腾讯 xLua 100% 一致）；需要极致长跑 P99 时可在 `E1`/`E2` 显式开启 `XZLUA_INLINE_VECTORS` 宏。
  - **运行时紧急熔断开关**：`XLua.XZRuntimeOptions.EnableNativeFastPath = false`（`volatile` 惰性门控，关闭后完全跳过原生 ABI 探针，配合 `env.NativeFastPathActive` 查询），无需重编包即可线上灰度止损。
- **六端跨平台与 Fail-Closed 发布门禁**：支持 **Windows x64、macOS Universal2、Linux x86_64、Android ARM64/x86_64、iOS ARM64、PS5 (`__PROSPERO__`)**；全部内置二进制强制通过纯 Python Fail-Closed 合规门禁（Win64 `PE32+` `IMAGE_FILE_DLL`、Android 16 KB `PT_LOAD p_align >= 0x4000` 与 `vaddr ≡ offset (mod 16KB)` 同余、Linux `manylinux_2_28` `GLIBC <= 2.28` / `CXXABI <= 1.3.11` / 禁用 `GLIBC_PRIVATE` + 静态 `libstdc++`、iOS ARM64 `ar` Mach-O 成员与 App Store TRC、macOS Universal2 `arm64 + x86_64` `MH_BUNDLE` + `Info.plist` 版本校验）。详见 [docs/cross-platform.md](docs/cross-platform.md)。

---

## 统一单包三引擎与上游版本映射（`com.funplus.xzlua` v`0.2.20`）

交付目录为 **[`dist/0.2.20/com.funplus.xzlua`](dist/0.2.20/com.funplus.xzlua)**，将 **`D+`、`E1`、`E2`** 合并为一个 UPM Package（不再拆分多包，不再包含仅作基准对照的 `D`），默认激活 **`E1`**，可在 Unity 内通过 **`Project Settings → XZLua`**（或菜单 **`XLua → XZLua Settings...`**）随时切换，切换配置保存在业务工程的 `ProjectSettings/XZLuaSettings.json` 中供团队与 CI 同步。

| 档位 | VM 内核与特性 | 适用平台 | 兼容 xLua 版本 & Commit | 参考 ZLua / ZLuaVM 版本 & Commit | 推荐场景 |
|---|---|---|---|---|---|
| **`E1`（默认推荐）** | ZLuaVM 解释器 + 字节码 IC + 默认严格 xLua 装箱向量（可选 `XZLUA_INLINE_VECTORS` 内联，无 JIT） | **全六端**（Win64 / macOS / Linux / Android / iOS / PS5） | `v2.1.16` (`e961a9367546`) | ZLua `1.2.0` (`53c47d025ab8`) + ZLuaVM (`36385f975020`) | **默认主力**：全平台一套无 W^X 限制、严守 xLua 标准语义、千类型内存与包体追平 `D+`、11-op 全胜 ZLua `1.73×` |
| **`E2`** | `E1` + 原生 x64 / ARM64 JIT | Win64 / macOS / Linux / Android（白名单外 W^X 平台构建期自动拦截） | `v2.1.16` (`e961a9367546`) | ZLua `1.2.0` (`53c47d025ab8`) + ZLuaVM (`36385f975020`) | 允许 JIT 的平台且存在重度纯 Lua 数值计算时，按端切换加速 |
| **`D+`** | 标准 Lua 5.3.5 + 共享原生桥接（装箱向量、无 JIT） | **全六端**（Win64 / macOS / Linux / Android / iOS / PS5） | `v2.1.16` (`e961a9367546`) | ZLua `1.2.0` (`53c47d025ab8`)（对象池/工具设计参考，VM 为标准 Lua `5.3.5`） | 坚持标准 Lua 5.3.5 VM 的保守项目 |

完整 40 位 Git Commit ID、原生源码指纹（`nativeInputs`）与各端插件 SHA-256 均已写入 [`package.json`](dist/0.2.20/com.funplus.xzlua/package.json)、[`Plugins~/manifest.json`](dist/0.2.20/com.funplus.xzlua/Plugins~/manifest.json) 并在 Unity Settings UI 中可直接查看与一键复制。

### 预编译多平台原生插件（开箱内置）

[`dist/0.2.20/com.funplus.xzlua/Runtime/Plugins`](dist/0.2.20/com.funplus.xzlua/Runtime/Plugins)（默认 `E1`）与 `Plugins~/{bridge,aot,jit}/` 已直接内置全部 5 个公开平台的真机预编译二进制（共 17 份产物，由本地 MSVC/NDK 与 GitHub Actions `macos-15` Xcode / `manylinux_2_28` 实编、strip 并经 [tools/binary_gates.py](tools/binary_gates.py) 自动校验，[.github/workflows/build-plugins.yml](.github/workflows/build-plugins.yml)）：

| 平台 | 插件路径 | `D+` (`bridge`) | `E1` (`aot`，默认) | `E2` (`jit`) |
|---|---|---:|---:|---:|
| **Windows x64**（Editor + Player） | `x86_64/xlua.dll` | 341.5 KiB | 395.0 KiB | 471.5 KiB |
| **Android ARM64**（`arm64-v8a`，16 KB 页对齐） | `Android/libs/arm64-v8a/libxlua.so` | 611.0 KiB | 662.7 KiB | 746.0 KiB |
| **Android x86_64**（16 KB 页对齐） | `Android/libs/x86_64/libxlua.so` | 637.9 KiB | 688.6 KiB | 795.4 KiB |
| **iOS ARM64**（App Store TRC 合规） | `iOS/libxlua.a` | 645.7 KiB | 715.2 KiB | —（W^X 禁用） |
| **macOS Universal2**（`arm64` + `x86_64`，已 strip） | `macOS/xlua.bundle` | 784.4 KiB | 873.9 KiB | 1,020.0 KiB |
| **Linux x86_64**（`manylinux_2_28`，`GLIBC <= 2.28`，已 strip） | `Linux/x86_64/libxlua.so` | 547.2 KiB | 599.5 KiB | 687.6 KiB |
| **PS5**（`__PROSPERO__`） | `PS5/libxlua.a` | 私有 SDK `--overlay` 合入 | 私有 SDK `--overlay` 合入 | —（W^X 禁用） |

---

## 核心 Benchmark 概览（`0.2.13`）

测试环境：Unity `2022.3.62f2`，Win64 Editor Mono & Release IL2CPP（Minimal 裁剪），严格串行独立进程。对照基线：`A` = 腾讯原版 xLua 2.1.16（开启 Generate Code），`Z` = 原版 ZLua 1.2.0。

### 1. 60 项 xLua 兼容调用（Scale60 & GC60）

| 模式 | IL2CPP 几何均值 | IL2CPP 胜出 | IL2CPP 零分配 | Editor 几何均值 | Editor 零分配 |
|---|---:|---:|---:|---:|---:|
| xLua (`A`) | 1.000× | 60/60 | 50/60 | 1.000× | 50/60 |
| **`D+`** | **2.769×** | **60/60** | **60/60** | 1.029× | **60/60** |
| **`E1`** | **5.606×** | **60/60** | **60/60** | 1.177× | **60/60** |
| **`E2`** | **15.464×** | **60/60** | **60/60** | 1.450× | **60/60** |

### 2. 11 项共同绑定操作对标原版 ZLua 1.2.0（Player 10 轮 / Editor 5 轮）

| 候选 vs ZLua 1.2.0 | IL2CPP 几何均值 | 达标数 | IL2CPP 最低 / 最高单项 | Editor 几何均值 | 达标数 |
|---|---:|---:|---|---:|---:|
| **`D+`** | **1.399×** | **11/11** | `1.035×` (`packed`) / `2.080×` (`ranked`) | **2.371×** | **11/11** |
| **`E1`** | **1.728×** | **11/11** | `1.220×` (`cached`) / `2.243×` (`ranked`) | **2.179×** | **11/11** |
| **`E2`** | **1.756×** | **11/11** | `1.223×` (`cached`) / `2.335×` (`ranked`) | **2.133×** | **11/11** |

### 3. 1,200 帧游戏主循环长跑（500 实体 ECS + RPG 战斗 + 突发对象 GC）

| 引擎 | P50 (ms) | P95 (ms) | P99 (ms) | P99.9 (ms) | 稳态帧分配 | 托管 GC 次数 |
|---|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 0.5208 | 0.6030 | 0.9003 | 1.0088 | 4,800 B | 46 |
| ZLua 1.2.0 (`Z`) | 0.1626 | 0.2148 | 0.2861 | 0.3846 | 4,800 B | 84 |
| **`D+`** | 0.1410 | 0.2684 | 0.3326 | 0.5588 | **0 B** | **0** |
| **`E1`** | **0.0198** | **0.0214** | **0.0347** | **0.0760** | **0 B** | **0** |
| **`E2`** | **0.0110** | **0.0120** | **0.0249** | **0.0685** | **0 B** | **0** |

> `E1` P99 相比 ZLua 降低 **8.2×**、相比 xLua 降低 **25.9×**；`E2` P99 相比 ZLua 降低 **11.5×**、相比 xLua 降低 **36.2×**。

### 4. 千类型（1,000 类）D3D11 实机内存、包体体积与冷启动

| 引擎 | Managed 增量 | Private 增量 | Peak Working Set | Peak Commit | `GameAssembly.dll` | 千类型冷启动 |
|---|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | +0.289 MiB | +5.844 MiB | 118.477 MiB | 225.133 MiB | 21.472 MiB | — |
| ZLua 1.2.0 (`Z`) | +0.000 MiB | +11.406 MiB | 108.715 MiB | 228.570 MiB | 8.629 MiB | — |
| **`D+`** | **+0.000 MiB** | **+3.156 MiB** | **98.820 MiB** | **221.195 MiB** | **8.378 MiB** | **6.12 ms** |
| **`E1`** | **+0.000 MiB** | **+3.875 MiB** | **99.359 MiB** | **221.910 MiB** | **8.378 MiB** | **7.27 ms** |

> 更多逐项 60 案例数据、11 项全量明细、0/50/1000 触达率内存、跨帧释放审计与 ARM64/SysV/PS5 反汇编验证，请查阅 **[BENCHMARK.md](BENCHMARK.md)**。

---

## 快速上手

### 1. 安装 Unity Package（`com.funplus.xzlua`）

**方式 A · 本地同级目录安装（推荐，支持直接在 Unity UI 切换 `D+` / `E1` / `E2`）**

将仓库中的 [`dist/0.2.20/com.funplus.xzlua`](dist/0.2.20/com.funplus.xzlua) 复制到业务工程与 `Assets` 同级的 `XZLua/` 目录，在 `Packages/manifest.json` 中添加：

```json
{
  "dependencies": {
    "com.funplus.xzlua": "file:../XZLua"
  }
}
```

**方式 B · Git URL 直接安装（默认开箱即用 `E1`，在 UI 点击 `Embed Package` 即可转为可切换）**

```json
{
  "dependencies": {
    "com.funplus.xzlua": "https://github.com/killop/xzlua.git?path=dist/0.2.20/com.funplus.xzlua"
  }
}
```

### 2. 在 Unity UI / CI 中切换引擎

- **Editor UI**：打开 **`Project Settings → XZLua`**（或菜单 **`XLua → XZLua Settings...`**），在 `D+` / `E1` / `E2` 间单选并点击 **`Apply Engine`**（内置两阶段无残缺事务回滚、空目录清理、进程级宿主插件占用检测、Linux/macOS 原子替换与 `SessionState` 重启态隔离，以及打包期 `BuildPlayerProcessor(-200)` 自动同步与 JIT 白名单 W^X 校验）；界面同时展示各档位兼容的 xLua / 参考 ZLua / ZLuaVM Commit ID、插件 SHA-256，以及采用嵌套块/表容器栈、Lua 5.3 右值优先求值（支持 `local CS = CS`、多变量别名、表构造器闭包、程序集限定闭泛型与多维数组）及零依赖 ECMA-335 `PeTypeDefReader`（直接扫描 Player DLL 中的 `#if !UNITY_EDITOR` 类型）的 **Lua `CS.*` 防裁剪自动 `link.xml` 扫描器**（`Off` / `WarnOnly` / `AutoPreserve`，经 `IUnityLinkerProcessor` 在 IL2CPP 构建期自动注入）。
- **CI / 批处理**：设置环境变量 `XZ_ENGINE=D+|E1|E2` 并执行 `-executeMethod CSObjectWrapEditor.XZLuaEngineSwitcher.SwitchEngineFromCommandLine`。
- **源码重建统一包与离线回归**：

```powershell
# 从已验证的原生构建产物组装到新的输出目录（生成 com.funplus.xzlua、.tgz、validation.json）
python -B tools/funplus_upm.py --plugins-dir test/build-0.2.20 --out test/rebuilt-0.2.20 --version 0.2.20

# 按引擎合入任意平台（win64/android-arm64/android-x86_64/ios-arm64/macos-universal/linux-x86_64/ps5）
# 自动拒绝 E2 合入 iOS/PS5 并在写盘前执行 Fail-Closed 二进制门禁
python -B tools/funplus_upm.py --overlay dist/0.2.20/com.funplus.xzlua E1 ps5 path\to\libxlua.a
python -B tools/funplus_upm.py --refresh-validation dist/0.2.20/com.funplus.xzlua

# 四套标准测试与发版流程（详见 docs/workflows.md）
# 1. 轻量级测试（195 项全绿 ~1 分钟；纯改 C# 可加 --managed-only 约 30 秒）
python -B tools/run_tests.py --tier 1
# 2. 小版本快发（<10 分钟自动分流通道 A/B + 自动打版本 Tag vX.Y.Z；默认 --dry-run）
python -B tools/release_patch.py --version 0.2.21 --execute --push
# 3. 大版本（完整 Tier 1 + 5 端 CI + 干净工作区 Unity IL2CPP/Mono + 打 Tag，需显式授权）
python -B tools/run_tests.py --tier 2 --approve-tier2
# 4. 终极测试（Tier 1 + Tier 2 + 809 项 Parity + Soak + 差分 Fuzz + 变异测试，需显式授权）
python -B tools/run_tests.py --tier 3 --approve-tier3
```

详细安装、切换原理与从旧版 xLua 迁移步骤见 [docs/upm.md](docs/upm.md)。

### 3. 基本用法与运行时开关

```csharp
using XLua;

// 可选：热更配置发现异常时，在创建 LuaEnv 前一键熔断原生快路径，安全退回共享 C# 路径
// XZRuntimeOptions.EnableNativeFastPath = false;

using (var env = new LuaEnv())
{
    // 查询当前 LuaEnv 是否通过 ABI 自检并运行在原生快路径
    bool fast = env.NativeFastPathActive;

    // 可选：拒绝 params 变参的隐式数值/字符串转换（默认沿用 xLua 兼容行为）
    // env.StrictParams = true;

    // 可选：关闭 LuaEnv.Tick() 按 Lua 堆增长推进增量 GC（改为完全手动调度）
    // env.GcOnGrowth = false;

    object[] result = env.DoString("local v = CS.UnityEngine.Vector3(1, 2, 3) return v.x + v.y");
    UnityEngine.Debug.Log($"fast={fast}, result={result[0]}");
}
```

常用编译期宏（可按项目需求配置于 `Scripting Define Symbols` / `csc.rsp`）：
- `XZLUA_INLINE_VECTORS`：在 `E1`/`E2` 中显式启用 ZLuaVM 内联 `Vector2`/`Vector3` 值语义（极致长跑 P99，默认关闭以 100% 严守原版 xLua 装箱语义；如同时定义 `XZLUA_BOXED_VECTORS` 则强制装箱优先）。开启该可选宏时，直接字段/下标写入（`v.x = 5`、`v[0] = 5`）原地生效，但原地修改型成员方法（如 `v:Set(...)`、`v:Normalize()`、`v:Scale(...)`）作用于按值传入的副本，不会回写 Lua 局部变量 `v`。
- `XZLUA_FRESH_STRINGS`：关闭短字符串（≤ 256 B）复用缓存，每次转换均分配新 `string`。
- `XLUA_NO_LUASOCKET`：裁剪 LuaSocket 注册（`UNITY_PS5` 默认自动裁剪，原生编译配 `--no-luasocket`）。
- `XZLUA_PS5_PRX`：PS5 使用 PRX 动态库而非静态链接 `"__Internal"` 时开启。

---

## 文档导航

| 文档 | 内容 |
|---|---|
| [BENCHMARK.md](BENCHMARK.md) | 完整基准测试报告（60 项逐项明细、11-op 对标、1,200 帧 P99、千类型内存与跨平台反汇编、复现命令与全版本索引） |
| [reports/aligned/Results.md](reports/aligned/Results.md) | `0.2.13` 正式发布实测报告与原始证据目录 |
| [docs/workflows.md](docs/workflows.md) | 四套固化流程规范（轻量级测试 / 小版本 / 大版本 / 终极测试）与版本 Tag 规范 |
| [docs/cross-platform.md](docs/cross-platform.md) | 六端跨平台构建指南（Windows / macOS / Linux / Android / iOS / PS5、ABI、TRC 与 NDA 隔离） |
| [docs/upm.md](docs/upm.md) | UPM 安装、升级与旧版 xLua 迁移指南 |
| [docs/binding.md](docs/binding.md) | 共享绑定机制、回退规则、对象池与生命周期说明 |
| [PLAN.md](PLAN.md) | 架构设计目标与验收基线 |

---

## 仓库结构

```text
dist/0.2.20/com.funplus.xzlua/  统一单包 Unity Package（含 D+/E1/E2 三档 5 端公开预编译插件、切换器与 Project Settings UI）
upm/Editor/                     统一单包 Editor 源码（XZLuaSettings、XZLuaEngineSwitcher、XZLuaSettingsProvider、XZLuaLinkScanner）
runtime/                        共享 C# 绑定运行时、按需签名执行器与自动代码生成器（Editor Mono & IL2CPP 共用）
native/                         跨平台 C/C++ 原生桥接、对象池、ABI 自检、院内异常守卫与多端适配层（冻结上游置于 native/xlua、native/zluavm）
patches/                        对锁定 xLua v2.1.16 源码的最小可重放补丁集
tools/                          构建、UPM 打包、纯 Python 二进制合规门禁、累计制三档测试体系（run_tests.py）与基准探针
reports/                        各版本（0.2.1 – 0.2.20）已核验实测报告与原始 JSON/CSV 证据
docs/                           安装、绑定语义与六端跨平台指南
baselines/                      锁定上游依赖校验清单（xLua / ZLua / Lua 5.3.5）
vendor/                         锁定上游源码快照（按各自上游许可证分发）
```

## 上游依赖与许可

- 基于腾讯 **xLua v2.1.16**（`vendor/Tencent-xLua/LICENSE.TXT`，BSD-3-Clause）
- 标准 Lua 内核 **Lua 5.3.5**（`vendor/lua-5.3.5`，MIT）
- VM 与对象存储参考/集成 **ZLua 1.2.0**（`vendor/Code-Philosophy-ZLua/LICENSE`、`native/zluavm/LICENSE`）
