# XZLua 0.2.13 三档全对齐、运行时紧急熔断开关与 E1 千类型全量验证

Unity 2022.3.62f2，Win64（Editor Mono 与 Release IL2CPP，Minimal 裁剪）及 Android ARM64 / System V AMD64 / PS5 `__PROSPERO__` 交叉编译与反汇编验证。所有 Unity 进程均串行执行。

本版本完成 **D+ / E1 / E2 三档原生后端的最终细节对齐与验证矩阵全补齐**：

1. **三档双端 60/60 全零分配对齐**：通过编译期 staging 为 `E1`/`E2` 补齐 0-upvalue 无状态闭包缓存写屏障（不改动冻结上游 `native/zluavm/lvm.cpp` 与 `baselines/native.json`），将 `E1` 在 Editor Mono 上的 `GC60` 从 `59/60` 推进至 **`60/60`**——至此 `D+`、`E1`、`E2` 在 **IL2CPP Player 与 Editor Mono 上全部达成 60/60 零托管分配**，且在 IL2CPP Player 上全部 **60/60 超过 xLua**。
2. **三档 1,200 帧稳态严格 `0 B` 分配对齐**：根因定位并消除 `E1`/`E2` 在 1,200 帧长跑中每次 200 帧 burst 之后多出的 `64 B`（`5 × 64 B = 320 B`）托管分配——在 `lvm.cpp` 的 `OP_GETTABUP`/`OP_GETTABLE`/`OP_SETTABUP`/`OP_SETTABLE` 过期 IC 路径对已有 userdata 槽位执行原生重填，彻底消除 epoch 刷新后回退 C# 装箱。最终 `D+`、`E1`、`E2` 全部达成 **稳态 `0 B` 分配、0 次托管 GC**，且 `E1` P99 从 `0.0399 ms` 进一步降至 **`0.0347 ms`**（比 ZLua 低 **8.2×**、比 xLua 低 **25.9×**），`E2` P99 降至 **`0.0249 ms`**（比 ZLua 低 **11.5×**、比 xLua 低 **36.2×**）。
3. **11 项共同操作三档全覆盖并全胜 ZLua 1.2.0**：首次将 `E1` 纳入 `--all-profiles --require-zlua D+ E1 E2` 同机 10 轮 Player / 5 轮 Editor 回归，`D+`（`1.399×`）、`E1`（**`1.728×`**，最低 `1.2201×`）、`E2`（`1.756×`）全部 **11/11 双端全胜原版 ZLua 1.2.0**。
4. **`E1` 千类型（1,000 类）完整内存、D3D11 实机回放、包体体积、冷启动与跨帧泄漏审计**：`E1` 在 4 路 D3D11 实机回放中与 `D+` 保持同一量级（Private 增量 **`+3.875 MiB`**，仅 ZLua `+11.406 MiB` 的 **34.0%**；Peak Working Set **`99.359 MiB`**，比 ZLua 低 **9.36 MiB**、比 xLua 低 **19.12 MiB**；托管增量 **`0.000 MiB`**；`GameAssembly.dll` 与 `D+` 逐字节一致 `8.378 MiB`，比 ZLua 小 `257 KiB`、比 xLua 小 `13.09 MiB`；千类型冷启动 **`7.274 ms`**；Player/Editor 跨帧释放与所有者审计全归零）。
5. **运行时紧急熔断降级开关**：新增 `XLua.XZRuntimeOptions.EnableNativeFastPath`（默认 `true`，在 `LuaEnv` 构造期按实例快照至 `luaEnv.NativeFastPathActive` 与 `translator.NativeBindingActive`），支持线上不重编包一键安全降级至共享 C# 路径。

---

## 核心改动与源码边界

对照 [ZLua 1.2.0](../../baselines/zlua.json) 提交 `53c47d025ab8005140623c429771083234f6bfbb`（[上游校验记录](upstream.json)）；冻结上游目录 `native/zluavm/*`、`native/xlua/*`、`baselines/native.json` 零改动。

- **ZLuaVM 编译期 Staging（[native.py](../../tools/native.py) `zluavm_dispatch()`）**：在编译临时目录生成 `out/lvm.cpp`（可完全逆向还原为冻结 `native/zluavm/lvm.cpp`）：
  1. `pushclosure` 补齐 `else if (p->sizeupvalues == 0) { p->cache = ncl; luaC_objbarrier(L, p, ncl); }`，与 `D+` 的标准 Lua 5.3.5 无上值闭包缓存写屏障完全对齐。
  2. 在 `OP_GETTABUP`/`OP_GETTABLE`/`OP_SETTABUP`/`OP_SETTABLE` 回退 `luaV_finishget`/`settableProtected` 前，仅针对已填充且因 Lua 临时表回收触发 epoch 递增而过期的 userdata IC（`ic->kind != ZLUA_IC_EMPTY && ic->epoch != ...`）直接调用 `zlua_ic_populate_access` + `zlua_ic_try_get` / `zlua_ic_try_set` 原生重填；保留冷槽位（`ZLUA_IC_EMPTY`）首次访问契约，8 宿主 × 809 项观测 0 差异。
- **运行时紧急降级开关（[Binding.cs](../../runtime/Binding.cs)、[ScalarHost.cs](../../native/ScalarHost.cs)、[MethodCatalog.cs](../../runtime/MethodCatalog.cs)）**：新增 `XZRuntimeOptions.EnableNativeFastPath`、`LuaEnv.NativeFastPathActive`、`ObjectTranslator.NativeBindingActive`，按 `LuaEnv` 构造期快照门控原生快路径与 `MethodCatalog` 读取，确保单个 `LuaEnv` 生命周期内语义一致。
- **验证脚本扩展（[scale.py](../../tools/scale.py)、[replay.py](../zlua-memory/replay.py)）**：`scale.py` 将 `native_fields` 校验由仅 `D+` 扩展至全部原生宿主档位（`D+`/`E1`/`E2`）；`replay.py` 新增 `--e1` 参数支持 4 路（`A/Z/D+/E1`）同机 D3D11 轮换对比。

---

## 1. 1,200 帧长跑 P50 / P95 / P99 / P99.9 与稳态零分配对齐

[逐轮原始数据](frametime.json) · [汇总表](frametime.csv) · [探针脚本](../../tools/frametime.py)

负载与 `0.2.11` 完全一致：120 帧预热 + 1,200 帧连续采样（500 实体 ECS `Vector3` 数组/`List<Vector3>` 更新、100 轮 RPG 伤害/重载/字典加成、事件回调、每 200 帧突发 200 对象分配回收、`collectgarbage('step', 4)` + `LuaEnv.Tick()`），五档三轮交替执行取中位数，校验和精确一致（`checksum = 613225800`，`waves = 1320`）。

| 引擎 | P50 (ms) | P95 (ms) | P99 (ms) | P99.9 (ms) | Max (ms) | 稳态帧分配上限 | 1,200 帧稳态总分配 | 托管 GC 次数 | GC 最大停顿 (ms) | Lua 堆区间 (KiB) | ABI 自检掩码 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 0.5208 | 0.6030 | 0.9003 | 1.0088 | 1.0276 | 4,800 B | 5,731,200 B | 46 | 1.0102 | 102–282 | — |
| ZLua 1.2.0 (`Z`) | 0.1626 | 0.2148 | 0.2861 | 0.3846 | 0.5743 | 4,800 B | 5,731,200 B | 84 | 0.5743 | 107–329 | — |
| **0.2.13 `D+`** | **0.1410** | 0.2684 | 0.3326 | 0.5588 | 0.6795 | **0 B** | **0 B** | **0** | **0.0000** | 264–541 | `0x1FF` (511) |
| **0.2.13 `E1`** | **0.0198** | **0.0214** | **0.0347** | **0.0760** | **0.0799** | **0 B** | **0 B** | **0** | **0.0000** | 140–179 | `0x1FF` (511) |
| **0.2.13 `E2`** | **0.0110** | **0.0120** | **0.0249** | **0.0685** | **0.0792** | **0 B** | **0 B** | **0** | **0.0000** | 140–179 | `0x1FF` (511) |

相比 0.2.11：`E1` 与 `E2` 的稳态帧分配由 `64 B`（总计 `320 B`）彻底降为严格 **`0 B`**，与 `D+` 完全对齐；同时消除了 epoch 失效当帧回退 C# 的开销，使 `E1` P95 从 `0.0331 ms` 降至 **`0.0214 ms`**、P99 从 `0.0399 ms` 降至 **`0.0347 ms`**，`E2` P99 从 `0.0264 ms` 降至 **`0.0249 ms`**。

---

## 2. 60 项 xLua 兼容调用（Scale60 & GC60）

[xLua 为 1× 的逐项数据](Scale60.csv) · [每批分配最大值](GC60.csv) · [逐批原始分配](batches.json) · [计时与构建](scale60.json)

| 模式 | IL2CPP 均值 | 达标 | 最低单项 | IL2CPP 零分配 | Editor 均值 | 达标 | Editor 零分配 |
|---|---:|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 1.000× | 60 | 1.000× | 50/60 | 1.000× | 60 | 50/60 |
| `D` | 0.899× | 19 | 0.457× | 59/60 | 0.825× | 17 | 59/60 |
| **`D+`** | **2.769×** | **60/60** | **1.053×** | **60/60** | 1.029× | 24 | **60/60** |
| **`E1`** | **5.606×** | **60/60** | **1.002×** | **60/60** | 1.177× | 25 | **60/60** |
| **`E2`** | **15.464×** | **60/60** | **1.073×** | **60/60** | 1.450× | 25 | **60/60** |

相比 0.2.11：Editor Mono 上 `E1` 由 `59/60` 推进至 **`60/60`**，实现 `D+`/`E1`/`E2` 双端全员 60/60 零分配。

---

## 3. 11 项共同操作（D+ / E1 / E2 三档全量对标 ZLua 1.2.0）

[原版 ZLua 为 1×](vs-Z.csv) · [xLua 为 1×](vs-A.csv) · [各轮耗时](ops.json)

Player 10 轮、Editor 5 轮交替运行，启用 `--all-profiles --require-zlua D+ E1 E2`。

| 候选 vs ZLua 1.2.0 | IL2CPP 均值 | 达标 | 最低单项 | 最高单项 | `packed` | Editor 均值 | 达标 | 最低单项 |
|---|---:|---:|---|---|---:|---:|---:|---|
| **`D+` vs ZLua** | **1.399×** | **11/11** | `1.0349×` (`packed`) | `2.0796×` (`ranked`) | `1.0349×` | **2.371×** | **11/11** | `1.1028×` (`setProperty`) |
| **`E1` vs ZLua** | **1.728×** | **11/11** | **`1.2201×`** (`cached`) | `2.2425×` (`ranked`) | **`1.3588×`** | **2.179×** | **11/11** | `1.0526×` (`setProperty`) |
| **`E2` vs ZLua** | **1.756×** | **11/11** | **`1.2229×`** (`cached`) | `2.3346×` (`ranked`) | **`1.3598×`** | **2.133×** | **11/11** | `1.0176×` (`setProperty`) |

IL2CPP Player 上 `E1` 逐项对比 ZLua 1.2.0：`cached` `1.2201×`、`method` `1.2490×`、`packed` `1.3588×`、`optional` `1.6057×`、`property` `1.7907×`、`field` `1.8232×`、`overload` `1.9594×`、`setProperty` `1.9632×`、`setField` `2.0167×`、`params` `2.1772×`、`ranked` `2.2425×`——**11 项全部大幅领先，且与 `E2` 几乎持平（均值 `1.728×` vs `1.756×`）**。

---

## 4. `E1` 与 `D+` 千类型（1,000 类）内存、D3D11 实机回放、包体体积与冷启动

### 4.1 4 路 D3D11 实机同机回放（1,000 类型，3 轮中位数）

[4 路实机回放数据](comparison.json)

| 引擎 | Managed 增量 | Private 增量 | Lua 堆增量 | Peak Working Set | Peak Commit |
|---|---:|---:|---:|---:|---:|
| xLua 2.1.16 (`A`) | +0.289 MiB | +5.844 MiB | +4.087 MiB | 118.477 MiB | 225.133 MiB |
| ZLua 1.2.0 (`Z`) | +0.000 MiB | +11.406 MiB | +5.439 MiB | 108.715 MiB | 228.570 MiB |
| **0.2.13 `D+`** | **+0.000 MiB** | **+3.156 MiB** | **+1.958 MiB** | **98.820 MiB** | **221.195 MiB** |
| **0.2.13 `E1`** | **+0.000 MiB** | **+3.875 MiB** | **+2.892 MiB** | **99.359 MiB** | **221.910 MiB** |

实证结论：`E1` 在千类型场景下 Private 增量仅比 `D+` 多 **`0.72 MiB`**（来自 ZLuaVM 字节码指令点槽与元数据表），但仍比原版 ZLua 1.2.0 节省 **`7.53 MiB`**（减少 **66.0%**），Peak Working Set 比 ZLua 低 **`9.36 MiB`**、比 xLua 低 **`19.12 MiB`**，Peak Commit 比 ZLua 低 **`6.66 MiB`**，且 Managed 增量为严格 **`0.000 MiB`**。

### 4.2 千类型包体、代码段与生成代码体积

[体积明细](sizes.json)

| 产物 | `GameAssembly.dll` | 可执行代码段总计 | `global-metadata.dat` | `xlua.dll` | 整包 Player | 生成 `.cs` 文件 / 字节 |
|---|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 21.472 MiB | 16.848 MiB | 5,280,408 B | 525,824 B | 63.776 MiB | 1,005 / 21.44 MB |
| ZLua 1.2.0 (`Z`) | 8.629 MiB | 5.615 MiB | 3,123,288 B | — (内嵌) | 48.188 MiB | — |
| **0.2.13 `D+`** | **8.378 MiB** | 5.655 MiB | 3,272,560 B | 328,192 B | 48.402 MiB | **6 / 379.7 KB** |
| **0.2.13 `E1`** | **8.378 MiB** | 5.702 MiB | 3,272,560 B | 381,952 B | 48.453 MiB | **6 / 379.7 KB** |

`E1` 与 `D+` 生成的 `GameAssembly.dll`、`global-metadata.dat` 与 6 份生成 C# 文件逐字节一致（`GenericInstTable = 1154`、`GenericMethodFunctions = 7277`、`layoutDefinitions = 0`），整包差距仅来自原生插件 `xlua.dll` 多 `52.5 KiB`。

### 4.3 千类型冷启动与 20,000 对象驻留/释放

[D+ 冷启动](scale.json) · [E1 冷启动](scale-E1.json) · [D+ 驻留诊断](after.json) · [E1 驻留诊断](after-E1.json)

- **千类型冷启动（headless Player，3 轮中位数）**：`D+` 展开 1,000 类型 `spread = 6.119 ms`、`repeat`（20,000 次热调用）`= 0.217 ms`；`E1` `spread = 7.274 ms`（`< 10 ms` 单帧内完成）、`repeat = 0.261 ms`，且 `D+` 与 `E1` 均达成 `fields = 0`（零托管字段委托）。
- **千类型驻留与 20,000 对象释放（3 轮中位数）**：注册 1,000 类型后 `D+` 与 `E1` 的托管堆增量均为 **`0 KiB`**；创建 20,000 对象（托管 `+1,564 KiB`）并释放 `settled` 后，`D+` 回落至 `+8 KiB`、`E1` 回落至 **`+4 KiB`**，无任何托管对象滞留。

---

## 5. 契约一致性、跨帧释放审计与五端跨平台构建

- **行为契约（[parity.json](parity.json)）**：`D` / `D+` / `E1` / `E2` ×（Editor Mono + IL2CPP Player）**8 宿主 × 809 项观测 = 0 差异**，全部 `storageEnvironments == 2`，与 `0.2.11`/`0.2.12` 逐项一致。
- **动态注册（[registration.json](registration.json)）**：`A`、`D+`、`E1` 全部双端通过 `registration-ok|12|20`。
- **跨帧释放与所有者审计**：[lifetime-D+.json](lifetime-D+.json) / [audit-D+.json](audit-D+.json) / [editor-D+.json](editor-D+.json) 与 [lifetime-E1.json](lifetime-E1.json) / [audit-E1.json](audit-E1.json) / [editor-E1.json](editor-E1.json) 双档全通——`D+` 与 `E1` 在 Player 与 Editor 的 `fixed`/`grow` 模式下均满足 `weak[3] == 0`、18 项释放计数全平衡、`post2.plans == 0`、`post2.owners == []`。
- **五端跨平台 ABI / TRC / PS5 验证（[cross_abi.json](cross_abi.json) · [dist/0.2.13](../../dist/0.2.13/)）**：
  - Android ARM64（AAPCS64 HFA `s0–s2` + POD12 `x0–x2`）：`bridge` `607,056 B`、`aot` `657,392 B`、`jit` `742,704 B`。
  - Android x86_64 / System V AMD64（`xmm0–xmm1` + `rsi/rdx`）：`bridge` `631,704 B`、`aot` `681,440 B`、`jit` `789,920 B`。
  - PS5 `__PROSPERO__` 静态校验（`ps5WxCompileErrorVerified`、`ps5NoDlfcnVerified`、`ps5NoHardMonoGcRootVerified`、59 静态 `il2cpp_*` 符号）与 iOS/PS5 合规无 Socket 校验全部通过。
  - [dist/0.2.13/upm](../../dist/0.2.13/upm) 与 [dist/0.2.13/assets](../../dist/0.2.13/assets) 均已通过完整哈希与多平台 `.meta` 校验。
