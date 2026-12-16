# XZLua 0.2.10 原生对象存储、按需类型发现与包体优化对照

Unity 2022.3.62f2，Win64，Editor Mono 与 Release IL2CPP，Minimal 裁剪。D 使用腾讯插件，D+ 使用标准 Lua 5.3.5 与共享桥，E1、E2 分别使用 ZLuaVM 解释器、JIT。所有 Unity 进程串行运行。

**D+ 千类型 D3D11 回收后的托管堆增量从 0.555 MiB（568 KiB）降至 0.000 MiB（0 KiB），与原版 ZLua 持平。** 持有 50,000 个实例的托管堆增量从 5,088 KiB 降至 1,564 KiB（降低 69.3%，与原版 ZLua 的 1,564 KiB 持平）。千类型首次展开耗时从 43.294 ms 降至 6.262 ms（提速 6.9×，较 ZLua 约 23.8 ms 快 3.8×）；预热 10,000 次重复调用从 0.289 ms 降至 0.213 ms。完整 Player 体积缩小 1.134 MiB（1,189,481 字节）至 48.389 MiB，其中 `GameAssembly.dll` 比原版 ZLua 小 264.5 KiB，剩余 +205.5 KiB（+0.42%）来自完整 xLua 运行时兼容层与内置 LuaSocket。

## 架构与源码边界

对照 [ZLua 1.2.0](../../baselines/zlua.json) 提交 `53c47d025ab8005140623c429771083234f6bfbb`。本次从该提交重放 4 份上游绑定输入，逐份核对四个发行包，实际编译片段的 SHA-256 见[上游校验记录](upstream.json)。

- **Editor Mono 与 IL2CPP 语义统一**：重载选择、数值转换、异常传播、事件退订与多环境隔离规则保持唯一 C# 规范实现。IL2CPP Win64 Player 上的原生加速层仅作无反射快路径；任何不支持的形态、钩子、只读字段写、事件绑定或反射请求均懒物化 `System.Type` 并交回同一套 `ObjectTranslator` / `MethodWarpsCache` 规则。
- **每环境原生对象槽池（[native_store.inl](../../native/native_store.inl)）**：每个 `LuaEnv` 拥有独立的 `NativeObjectStore`（绝不共享进程级全局状态），按 4,096 槽（32 KiB）分页并通过 `mono_gc_register_root` 注册 GC 根（释放时清零并回收至零化页池）；配套 16 B/项开放定址反向身份表（`NativeReverseMap`，支持后移删除与 `Tick()` 收缩）和单元素 `bridgeBox` 传递槽，消除 5 万活对象下的托管 `Dictionary<object, int>` 与 `ObjectSlot[]` 占用。Editor Mono 与 `D` 继续直接使用 [ZLua 托管对象槽源码](../../vendor/Code-Philosophy-ZLua/Runtime/Mono/Marshaling/ObjectRegistry.cs)。
- **每环境 `Il2CppClass*` 懒类型发现（[native_types.inl](../../native/native_types.inl)）**：拦截每环境的 `xlua.import_type`（并支持 C# 侧首次推入的简单公开类），在未触发 `il2cpp_type_get_object` 创建 `RuntimeType` 托管对象的前提下构建懒方法/字段元表与原生无参构造（`il2cpp_object_new` + `xzlua_invoke_ctor`）及原生直调闭包（`xzlua_native_action_fast`）；无托管清理标记的对象由 `xzlua_native_gc` 纯原生回收，零 P/Invoke。
- **零特性删减的包体瘦身**：
  - [SignatureGenerator.cs](../../runtime/Editor/SignatureGenerator.cs) 将纯原生覆盖的简单类签名分支与 `Layout<O>` 包装在 `#if XZLUA_MANAGED_FIELDS` 下，IL2CPP Win64 Player 消除全部 1,000 个 Actor 的 `GenericInst` 膨胀（`GenericInstTable` 从 2,406 降至 1,154，`layoutDefinitions` 归零），Editor Mono 与 `D` 保持完整强类型委托。
  - [upm.py](../../tools/upm.py) 将可选的 `SignatureLoader.cs` 划入独立 `XZLua.SignatureLoader.asmdef`（`autoReferenced: true`），未使用签名加载器时不再把 RSA/AES/DES/X509/BigInteger 加密栈拉入 `mscorlib.dll`（减少约 192 KiB 裁剪后 IL）。
  - [009-lean-runtime.patch](../../patches/009-lean-runtime.patch) 以线性扫描替换 `TemplateEngine.cs` 的 `Regex` 与 `TypeExtensions.cs` 的 LINQ；[Layout.cs](../../native/Layout.cs)、[ObjectStorage.cs](../../runtime/ObjectStorage.cs)、[CallbackSlots.cs](../../runtime/CallbackSlots.cs)、[MethodCatalog.cs](../../runtime/MethodCatalog.cs)、[ShortText.cs](../../runtime/ShortText.cs)、[LuaEventSubscriptions.cs](../../runtime/LuaEventSubscriptions.cs) 及补丁消除 `ValueTuple`、`Queue<GCAction>`、`Stack<int>`、`HashSet<Type>` 与值类型集合/数组泛型膨胀。
  - [native.py](../../tools/native.py) 对热 VM 文件保持 `/O2`，对冷解析/标准库/LuaSocket 文件启用 `/O1`，并开启 `/GR- /Gy /OPT:REF /OPT:ICF`（禁用会破坏解释器寄存器分配的 `/GL /LTCG`），使 `bridge/xlua.dll` 缩至 324,608 字节（小于 0.2.9 的 325,632 字节）。

## 千类型资源

[本轮 D+、ZLua、xLua](comparison.json) · [0.2.9 历史记录](../demand/comparison.json) · [代码段、文件大小和哈希](sizes.json)

D3D11，1280 × 720。工程声明 1,000 个类型，每类有 18 个普通方法、1 个字段、1 个事件。每档三个独立进程，表内为三次中位数，单位 MiB。增量按进程内热调用并回收后的 `repeat` 减去 `empty`，峰值从进程启动起统计。

| 指标 | 0.2.9 D+ | 0.2.10 D+ | ZLua 1.2.0 | xLua 2.1.16 |
|---|---:|---:|---:|---:|
| 托管堆增量 | 0.555 | **0.000** | 0.000 | 0.289 |
| 私有提交增量 | 6.527 | **3.387** | 11.410 | 5.898 |
| Lua 堆增量 | 2.513 | **1.958** | 5.439 | 4.087 |
| 工作集峰值 | 103.930 | **98.891** | 108.867 | 118.711 |
| 进程提交峰值 | 223.180 | **219.336** | 228.547 | 223.914 |
| 完整 Player | 49.523 | **48.389** | 48.188 | 63.776 |
| `GameAssembly.dll` | 9.323 | **8.371** | 8.629 | 21.472 |
| 二进制代码段合计 | 6.304 | **5.647** | 5.615 | 16.848 |

独立的[无图形千类型计时](scale.json)与 [0.2.9](../demand/scale.json)、[0.2.8](../shared/scale.json) 比较（三进程中位数）：

| 阶段 | 0.2.8 D+ | 0.2.9 D+ | 0.2.10 D+ |
|---|---:|---:|---:|
| `one`（首个类型） | 0.006 ms | 0.006 ms | **0.005 ms** |
| `spread`（首次展开其余 999 类） | 40.131 ms | 43.294 ms | **6.262 ms** |
| `warm`（首次 10,000 次调用） | 0.324 ms | 0.308 ms | **0.225 ms** |
| `repeat`（重复 10,000 次调用） | 0.321 ms | 0.289 ms | **0.213 ms** |

AOT 统计：`GenericInstTable` 从 2,406 降至 1,154，`GenericMethodFunctions` 从 9,209 降至 7,277，`MethodSpecTable` 从 12,330 降至 9,190，`layoutDefinitions` 与 `objectFloatDefinitions` 均降至 0。`GameAssembly.dll` 缩减 997,888 字节（比 ZLua 小 270,848 字节），`global-metadata.dat` 缩减 190,608 字节。

## 托管堆分阶段对照

[0.2.10](after.json) · [0.2.9](../demand/after.json) · [ZLua 原版同负载历史样本](../shared/zlua.json) · [测量脚本](../../tools/retention.py)

无图形模式，每阶段主动回收 Lua 和托管堆。按 `GC.GetTotalMemory` 与空环境的差值统计，单位 KiB，三进程中位数。保留一个存活实例，并在压力回落后验证其可正确调用。

| 阶段 | 0.2.9 D+ | 0.2.10 D+ | ZLua 1.2.0 | 0.2.10 私有提交增量 (KiB) | ZLua 私有提交增量 (KiB) |
|---|---:|---:|---:|---:|---:|
| 仅查找 1,000 个类型 | 380 | **0** | 0 | **2,940** | 10,972 |
| 逐类构造、调用并读取字段 | 604 | **4** | 0 | **3,148** | 11,688 |
| 持有 1,000 个实例 | 636 | **32** | 32 | **3,288** | 11,688 |
| 释放 1,000 个实例 | 608 | **8** | 0 | **3,288** | 11,688 |
| 持有 50,000 个同类实例 | 5,088 | **1,564** | 1,564 | **14,128** | 23,248 |
| 释放 50,000 个实例 | 544 | **8** | 0 | **11,044** | 22,008 |
| 释放并再次回收（settled） | 544 | **8** | 0 | **8,740** | 16,308 |
| 再显式反射全部类型和成员 | 1,916 | **1,472** | 1,472 | **11,912** | — |

说明：50,000 个 `Actor00000` 对象本身占 `50,000 × 32 B = 1,562.5 KiB`（按 Boehm 4 KiB 页向上取整即 `1,564 KiB`），已触达物理下限。`settled` 剩余 8 KiB 为 Boehm 4 KiB 块粒度下被测试脚本全局活实例 `a` 及测试框架偶发占据的 2 个页块（显式反射后 `managed4` 与 ZLua 精确相等，均为 1,472 KiB）。

## 60 项 xLua 兼容调用

[xLua 为 1× 的逐项数据](Scale60.csv) · [每批分配最大值](GC60.csv) · [逐批原始分配](batches.json) · [计时与构建](scale60.json)

每项耗时取五批中位数，再取三轮进程中位数，对 60 项未舍入倍数取几何平均。零分配要求三轮所有批次均为零。

| 模式 | IL2CPP 均值 | 达标 | 零分配 | Editor 均值 | 达标 | 零分配 |
|---|---:|---:|---:|---:|---:|---:|
| xLua | 1.000× | 60 | 50 | 1.000× | 60 | 49 |
| D | 0.903× | 21 | 57 | 0.824× | 15 | 57 |
| D+ | **2.812×** | **60/60** | **59/60** | 1.048× | 23 | 58/60 |
| E1 | **5.698×** | **60/60** | **60/60** | 1.215× | 26 | 58/60 |
| E2 | **15.782×** | **60/60** | **60/60** | 1.472× | 26 | 58/60 |

IL2CPP 上 `D+`、`E1`、`E2` 全部 60/60 超过 xLua（最低单项分别为 `1.059×`、`1.078×`、`1.084×`），且 `E1` 与 `E2` 均达到 60/60 零托管分配。

## 11 项共同操作

[原版 ZLua 为 1×](vs-Z.csv) · [xLua 为 1×](vs-A.csv) · [各轮耗时](ops.json)

同轮轮换运行原版 ZLua 1.2.0、xLua 2.1.16、XZLua 0.2.10 `D+` 与 `E2`。每批 20,000 次，每个进程五批取中位数，Player 10 轮、Editor 5 轮，开启 `--require-zlua D+ E2` 强制要求每一项中位数均优于 ZLua。

| 候选 vs 基准 | IL2CPP 均值 | 达标 | 最低单项 | Editor 均值 | 达标 | 最低单项 |
|---|---:|---:|---:|---:|---:|---:|
| D+ vs ZLua | **1.340×** | **11/11** | 1.046× | **2.344×** | **11/11** | 1.056× |
| E2 vs ZLua | **1.703×** | **11/11** | 1.300× | **2.214×** | **11/11** | 1.071× |
| D+ vs xLua | **2.067×** | **11/11** | 1.559× | 0.568× | 1/11 | 0.382× |
| E2 vs xLua | **2.627×** | **11/11** | 1.528× | 0.537× | 0/11 | 0.362× |

## 正确性与契约验证

- [四模式 × 两宿主](parity.json) 各 809 项观测，与 0.2.9 逐项完全一致（0 差异），所有 8 宿主 `storageEnvironments == 2`。覆盖双环境、对象复用、超页释放、重载、异常、事件与原生懒物化回退。
- [类型名与环境隔离](registration.json) 验证 12 种类型键、跨命名空间同名类、只读实例字段、嵌套类型与双 `LuaEnv`，`D+` 与 `A` 双端均为 `registration-ok|12|20`。
- [常规生命周期](lifetime-D+.json)、[Player 跨帧审计](audit-D+.json)与 [Editor 跨帧审计](editor-D+.json) 验证所有负载 18 轮释放后 `weak[3] == 0`，跨帧 `post2` 残留计划与所有者均为 `(0, [])`。
- [打包摘要](builds.json) 校验 UPM 与 Assets 安装包脚本和插件一致；[离线回归](../../tools/test_native.py) 核对发布链、上游重放、三项缺口收敛、契约及基准数据。

## 复验命令

在 `D:\workspace\xzlua` 根目录设置 `$unity` 为 Unity.exe 路径，所有临时目录与工作目录置于 `D:\workspace\xzlua\test\` 下，串行运行：

```powershell
python -B tools/parity.py all --work test/v0210/parity --unity $unity --dist dist/0.2.10/upm
python -B tools/registration.py D+ --work test/v0210/reg --unity $unity --dist dist/0.2.10/upm
python -B tools/retention.py D+ --work test/v0210/hold --unity $unity --dist dist/0.2.10/upm
python -B tools/scale.py D+ --size 1000 --hosts player --runs 3 --work test/v0210/scale --unity $unity --dist dist/0.2.10/upm
python -B reports/zlua-memory/replay.py --work test/v0210/graphics --xlua test/mem33/types/A --zlua test/source28/original/Z --dplus test/v0210/scale/D+
foreach ($g in 'A','D','D+','E1','E2','measure') {
    python -B tools/scale_bench.py $g --work test/v0210/bench --unity $unity --dist dist/0.2.10/upm --runs 3
    if ($LASTEXITCODE -ne 0) { throw "Failed $g" }
}
foreach ($g in 'A','Z','D+','E2') {
    python -B tools/binding_bench.py $g --work test/v0210/ops --unity $unity --dist dist/0.2.10/upm --checkout ..\zxlua
    if ($LASTEXITCODE -ne 0) { throw "Failed $g" }
}
python -B tools/binding_bench.py measure --work test/v0210/ops --unity $unity --dist dist/0.2.10/upm --checkout ..\zxlua --player-runs 10 --editor-runs 5 --require-zlua D+ E2
python -B -m unittest discover -s tools
```
