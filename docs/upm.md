# XZLua Unity Package 安装、UI 引擎切换与升级指南

## 当前统一单包交付（`0.2.20` · `com.funplus.xzlua`）

从 `0.2.14` 起，发布路径统一为 **`dist/0.2.20/com.funplus.xzlua`**，将 **`D+`、`E1`、`E2`** 合并至同一个 UPM Package（不再拆分多包，不再打包纯托管对照组 `D`）。工程无需另装腾讯 xLua。

| 引擎 | 目录标签 | 内核说明 | 适用平台 | 兼容 xLua (Commit) | 参考 ZLua / ZLuaVM (Commit) |
|---|---|---|---|---|---|
| **`E1`（默认）** | `aot` | ZLuaVM 解释器 + 字节码 IC + 默认严格 xLua 装箱向量（可选 `XZLUA_INLINE_VECTORS` 内联） | Win64 / macOS / Linux / Android / iOS / PS5 | `v2.1.16` (`e961a93675468fb402acbe34e42d4f559c89fc46`) | ZLua `1.2.0` (`53c47d025ab8005140623c429771083234f6bfbb`) + ZLuaVM (`36385f975020b0196109441da81f17b7ab2ac6e4`) |
| **`E2`** | `jit` | `E1` + 原生 x64 / ARM64 JIT | Win64 / macOS / Linux / Android（白名单外 W^X 平台构建期禁止） | `v2.1.16` (`e961a93675468fb402acbe34e42d4f559c89fc46`) | ZLua `1.2.0` (`53c47d025ab8005140623c429771083234f6bfbb`) + ZLuaVM (`36385f975020b0196109441da81f17b7ab2ac6e4`) |
| **`D+`** | `bridge` | 标准 Lua 5.3.5 + 共享原生桥接 | Win64 / macOS / Linux / Android / iOS / PS5 | `v2.1.16` (`e961a93675468fb402acbe34e42d4f559c89fc46`) | ZLua `1.2.0` (`53c47d025ab8005140623c429771083234f6bfbb`)（VM 为标准 Lua `5.3.5`） |

### 安装方式

1. **本地同级目录（推荐，开箱支持 UI 切换）**：将 `dist/0.2.20/com.funplus.xzlua` 复制到与 `Assets` 同级的 `XZLua/` 目录，在 `Packages/manifest.json` 中加入：
   ```json
   {
     "dependencies": {
       "com.funplus.xzlua": "file:../XZLua"
     }
   }
   ```
2. **Git URL 安装**：在 `Packages/manifest.json` 中使用：
   ```json
   {
     "dependencies": {
       "com.funplus.xzlua": "https://github.com/killop/xzlua.git?path=dist/0.2.20/com.funplus.xzlua"
     }
   }
   ```
   只读 `PackageCache` 下默认运行 `E1`；如需在 Unity 内切换 `D+` / `E2`，可在 `Project Settings → XZLua` 点击 **Embed Package into Packages/com.funplus.xzlua** 一键转为本地可写包。

### UI 与构建期切换机制

- 三档原生插件二进制统一存于 Unity 资产库忽略的 `Plugins~/{bridge,aot,jit}/`（零同名 `xlua.dll` 冲突），内置 **Windows x64、Android ARM64/x86_64（16 KB 页对齐 + 同余，符合 Google Play Android 15+ 要求）、iOS ARM64（`D+`/`E1`）、macOS Universal2（`arm64+x86_64`，已 strip）、Linux x86_64（`manylinux_2_28`，`GLIBC <= 2.28` / `CXXABI <= 1.3.11`，已 strip）** 全部 5 端公开平台真机预编译二进制；`Runtime/Plugins/` 始终只保留当前激活档位的单套插件与稳定 `.meta` GUID（切至 `E2` 时自动移除 `iOS/libxlua.a` 并清理空 `iOS/` 目录与 `iOS.meta`，切回 `E1`/`D+` 时按原 GUID 自动还原父目录与插件 `.meta`）。
- PS5 插件受 Sony Prospero SDK NDA 协议限制，不内置于公开仓库，持有授权 SDK 的团队可按 [docs/cross-platform.md](cross-platform.md) 编译 `libxlua.a` 后通过下方 `--overlay` 命令一键合入 `D+` 或 `E1`。
- 在 Unity 中打开 **`Project Settings → XZLua`**（或菜单 **`XLua → XZLua Settings...`**），选择 `D+` / `E1` / `E2` 并点击 **Apply Engine**：
  - 写入项目侧配置文件 `ProjectSettings/XZLuaSettings.json`（原子 temp+move 写盘，推荐纳入业务工程 Git，团队成员拉取后启动 Editor 时自动同步对应档位）；进程内重启提示独立存于 `SessionState`（跨 Domain Reload 不丢失、不污染 VCS JSON、不误阻断 Player 构建或 CLI）。
  - **两阶段全有或全无事务切换**：先全量校验 SHA-256、只读属性（插件、`.meta` 与 `XZLuaSettings.json`，避免误把 Perforce 只读文件当 DLL 锁）与宿主进程加载态（Windows `GetModuleHandleExW` / macOS `_dyld_image_count` / Linux `/proc/self/maps`）；任一写入或删除失败自动按 `~` 备份全量回滚；Linux / macOS 采用同目录 staging + unlink/rename 原子换 inode 杜绝 `SIGBUS`，并在进程已加载旧引擎时返回 `AppliedRestartEditor`（Player 构建可直接继续，仅提示重启 Editor 以刷新 Play Mode）。
  - 构建期由 `XZLuaEngineBuildGuard`（继承 `BuildPlayerProcessor`，`callbackOrder = -200`，严格早于 `PlayerBindings` 与 `Generator`）按**显式 JIT 白名单**拦截所有非白名单 W^X 平台上的 `E2` 构建，并在缺失或非法 `manifest.json` 时 Fail-Closed 中止构建。
- CI / 批处理切换命令：
  ```powershell
  $env:XZ_ENGINE = "E2"
  & $unity -batchmode -nographics -quit -projectPath $proj -buildTarget Win64 -executeMethod CSObjectWrapEditor.XZLuaEngineSwitcher.SwitchEngineFromCommandLine
  ```
- 重建与附加平台合入命令（支持全部 7 个目标 `win64` / `android-arm64` / `android-x86_64` / `ios-arm64` / `macos-universal` / `linux-x86_64` / `ps5`，合入后记得 `--refresh-validation`）：
  ```powershell
  python -B tools/funplus_upm.py --plugins-dir test/build-0.2.20 --out test/rebuilt-0.2.20 --version 0.2.20
  python -B tools/funplus_upm.py --overlay dist/0.2.20/com.funplus.xzlua E1 ps5 path/to/libxlua.a
  python -B tools/funplus_upm.py --refresh-validation dist/0.2.20/com.funplus.xzlua
  ```

### Lua `CS.*` 自动防裁剪 `link.xml` 扫描器（可选增量层）

在 `Project Settings → XZLua` 中提供 **Lua `CS.*` Auto-Link Scanner**（配置持久化在 `ProjectSettings/XZLuaSettings.json`）：

- **三种模式**：
  - `Off`（默认）：沿用原有 `[LuaCallCSharp]` + `[ReflectionUse]` 自动生成 `Assets/XZLuaGenerated/link.xml`。
  - `WarnOnly`：构建前跑嵌套 Block/Table 容器栈与 Lua 5.3 右值优先求值扫描器（自动剔除注释与字符串，正确支持 `local CS = CS`、多变量别名、表构造器内闭包、`_G`/`_ENV.CS.*`、`for`/`repeat..until` 作用域、嵌套类 `CS["Outer+Inner"]`、程序集限定闭泛型 `CS["Dictionary\`2[[...]], mscorlib"]` 与多维数组 `CS["T[,]"]`，并在 `IUnityLinkerProcessor` 阶段用零依赖 ECMA-335 `PeTypeDefReader` 直接解析 `data.inputDirectory/*.dll` 发现 `#if !UNITY_EDITOR` Player 类型，绝不触碰 `Generator.luaenv` 锁 `xlua.dll`），打印漏配类型与未解析引用警告，不修改裁剪规则。
  - `AutoPreserve`：只把尚未被 `[LuaCallCSharp]`/`[ReflectionUse]` 覆盖的增量 Player 类型输出至 `Library/XZLua/link.lua-scan.xml`（所有 `<assembly>` 统一带 `ignoreIfMissing="1"`），通过 `IUnityLinkerProcessor.GenerateAdditionalLinkXmlFile` 在构建期直接注入 `UnityLinker`（构建过程绝不增删 `Assets/` 文件）。
- 界面内提供 **`Scan Lua CS.* Now`** 实时预览（新增防裁剪清单、未解析引用 `file:line` 警告与完整 XML 预览），CLI 入口为 `-executeMethod CSObjectWrapEditor.XZLuaLinkScanner.ScanFromCommandLine`。热更脚本未来可能调用的底层通用类仍建议保留显式 `[ReflectionUse]` / 手写 `link.xml` 白名单。

---

## Lua 5.1 / LuaJIT 迁移与高级宿主集成指南（`0.2.27+`）

### 1. 原生可选兼容宏 `-DXZLUA_COMPAT_5_1`（默认关闭）

默认构建严格遵循 Lua 5.3.5 标准语义。存量从 LuaJIT 2.1 / Lua 5.1 迁移的项目可在原生构建时传入 `--compat-51`（即 `-DXZLUA_COMPAT_5_1`）：

```powershell
python -B tools/native.py test/out-compat51 --target win64 --compat-51
python -B tools/build_linux.py test/out-linux-compat51 --compat-51
```

开启后在 `D+`、`E1`、`E2` 全档位透明提供：
- **Lua 5.1 表 `__eq` 规则**：仅在两侧表拥有**同一个 `__eq` 函数**时调用元方法（消除 `Quaternion == Vector3` 等异类表比较误调 `__eq` 报错）。
- **宽松 `table.insert` / `table.remove` + 扩展函数**：容忍越界索引不报错，并补齐 `table.maxn` 与 LuaJIT `table.new(narr, nrec)` / `table.clear(t)`。
- **`luaL_checkinteger` 有限浮点截断**：`string.format("%d", 1.5)`、`string.sub(s, 1, 2.5)`、`math.random(1, 3.5)` 等安全截断为整数（对 `NaN` / `Inf` / 非数值仍报错）。
- **5.1 标准库与 LuaJIT `bit.*`**：提供 `bit.tobit/bnot/band/bor/bxor/lshift/rshift/arshift/rol/ror/bswap/tohex`（同步注册至 `_G.bit` 与 `package.loaded["bit"]`）、`math.mod`、`LUA_COMPAT_MATHLIB`、`unpack`、`loadstring`。

### 2. 无法在 VM 层透明绕过的 5.1 → 5.3 业务侧必查 4 项

以下 4 项属于 Lua 5.3 语言与调试模型差异，业务侧从 LuaJIT / 5.1 迁移时需显式排查：

1. **`debug.getupvalue(fn, i)` 的 `_ENV` 槽位偏移**：
   Lua 5.3 中引用了全局变量的函数会把 `_ENV`（通常即 `_G`）按词法首次出现位置记为真实 upvalue（常位于槽位 `1`）。所有按固定序号 `debug.getupvalue(fn, 1)` 或无过滤遍历 upvalue 并对 `table` 做字段探测的代码都会错读 `_G`（甚至触发严格 `_G.__index` 报错）。**规避方式**：遍历 upvalue 时显式跳过 `name == "_ENV"`，或按名称查找并用 `rawget` 探测。
2. **`debug.getinfo(level)` 的尾调用栈帧折叠**：
   Lua 5.3 与 LuaJIT 一样会折叠尾调用栈帧。老代码若写 `local delta = jit and 1 or 0`，在 Lua 5.3 下 `jit == nil` 会导致栈深多算 1 层（日志行号全偏一层，在 C# 回调顶层闭包中 `debug.getinfo(3)` 返回 `nil` 崩溃）。**规避方式**：改为 `(jit or _VERSION >= "Lua 5.2") and 1 or 0` 并对 `info` 判空。
3. **`rawlen` 全局函数与普通表 `__len` 元方法**：
   Lua 5.3 新增全局 `rawlen`，且 `#t` 会触发普通表的 `__len` 元方法。旧库中的 `local rawlen = function(t) return #t end` 会遮蔽内置 `rawlen` 并在自定义 `__len` 表上产生错误结果。**规避方式**：改为 `local rawlen = rawlen or function(t) return #t end`。
4. **LuaJIT 探针 `pcall(require, "jit")` 类型校验**：
   无 `jit` 模块或宿主自定义 loader 兜底返回非 `table` 时，不能只判断 `if ok and jitLib then jitLib.status()`，须显式校验 `type(jitLib) == "table"`。

### 3. 宿主自定义 Codec、BOM 加载、动态热重载与 Dispose 选项

- **零分配原生 UTF-8 BOM 跳过**：`LuaEnv.LoadBuffer` 不再在 C# 侧复制切片 `byte[]`，直接将原始字节流透传至原生 `xluaL_loadbuffer`（不破坏宿主自定义尾标或加密头协议，原生层在进入 `luaL_loadbuffer` 前零拷贝跳过 `EF BB BF`）。
- **宽松 xLua 调用兜底（默认开启，可切换 `StrictParams = true`）**：当精确匹配失败且 `!StrictParams` 时，对单重载（含多余尾参裁剪/缺失尾参补 `nil`）以及多重载中实参个数唯一命中的签名，自动兼容 `nil -> bool/primitive/ref`、`number <-> string`、`number/string -> Enum`、`"" -> UnityEngine.Object`。
- **一等自定义值类型覆盖 `OverridePushAndGetAndUpdate<T>`**：需要用 Lua table 覆盖 `Vector2/3/4/Quaternion` 或 `GCOptimize` 结构体编解码的宿主，可直接调用 `translator.OverridePushAndGetAndUpdate<T>(push, get, update)`，自动同步更新 `codecVersion`、`InvalidateDerivedCasters`、`userCustomPushTypes`、`OnCodecChanged` 与 IL2CPP 原生快路径排除（`ExcludeNativeType`）。
- **Editor 动态 DLL 热重载（`XZLUA_DYNAMIC_NATIVE`）**：全部 `xlua.dll` 侧 `xzlua_*` / `zlua_fast_*` 原生导出已收口至单一文件 `Runtime/Native/XZNativeApi.cs`。启用 `XZLUA_DYNAMIC_NATIVE` 宏后，宿主只需在创建首个 `LuaEnv` 前调用一次 `XLua.XZNativeLoader.BindDynamic(name => GetProcAddress(hModule, name))` 即可自动完成全部原生符号绑定，后续小版本升级零改代码；卸载 DLL 前调用 `XZNativeLoader.UnbindDynamic()`。
- **残余委托显式清理与不漏关 VM（`0.2.28` / `0.2.29` / `0.2.30` 修复）**：
  - `LuaEnv.Dispose()` 采用**阶段隔离式收尾（staged teardown）**：严格预检、事件退订 `DetachEvents()`、最终 GC 收敛与底层 `Dispose(true)` 关闭各自独立处理异常。严格预检阶段即使 Lua `__gc` 终结器抛错，也会继续完成托管 GC 与 `refQueue` 收敛复核，仅在确证存在强持有外部未跟踪 C# 回调时保留 VM 供宿主释放后重试；若无外部回调阻塞关闭，即使 `__gc` 与自定义事件退订连续抛错，首次调用仍会完成 `lua_close`、注销 `ObjectTranslatorPool` 并清空 `_G = null`，完整保留首个原始异常与调用栈（单条次生异常挂在 `ex.Data["XZLua.DisposeCleanupException"]`，多条跨阶段次生异常聚合为 `AggregateException`；同一次 `DetachEvents()` 中多个事件同时退订失败时，全部独立原因额外聚合在 `ex.Data["XZLua.EventDetachExceptions"]`）。
  - 新增统一开关 `env.ThrowOnUntrackedDelegatesOnDispose`（默认 `true` 保持严格校验，以便在未释放 C# 委托时先抛 `InvalidOperationException` 并允许宿主释放或改调 `Dispose(true, true)`；设为 `false` 时 `using (var env = ...)` 与 `env.Dispose()` 自动先 `DetachEvents()` 再 `ClearDelegateBridges()`，正常场景无异常销毁 VM）。
  - 新增 `env.MaxCheckPerTick` 属性（默认 `20`，最小钳位为 `1`，在 `#if !XLUA_GENERAL` 下编译）：用于限制 `Tick()` 每帧在 `translator.objects.Check` 中巡检已销毁 `UnityEngine.Object` 的槽位上限（`refQueue` 中的待释放 Lua 引用仍会在每帧 `Tick()` 中完整排空）。

### 4. 原生内存瘦身与运行时内存治理（`0.2.28` / `0.2.29` / `0.2.30`）

- **单线程对齐小块 Slab 分配器（全三引擎 D+ / E1 / E2）**：`luaL_newstate()` 默认由内置零依赖单线程对齐 Slab（`native/xz_alloc.{h,cpp}`，16 KiB 对齐页、16–256 B 十档 size class、0 字节每块头开销、每档保留最多 1 张 16 KiB 热备用空页供同档复用——10 档单分配器上限 160 KiB，其余空页即时经 `free`/`_aligned_free` 释放，进程 RSS 何时回落由底层分配器与操作系统决定，`lua_close` 时全量释放，ASan/TSan 下自动旁路）接管，显著降低 Android bionic / iOS libmalloc / Windows CRT 的小块碎片与常驻 RSS。
- **ZLuaVM 核心结构体瘦身（E1 / E2）**：
  - `Table` `96 B → 64 B`（`-33%`）：将 `zlua_index`/`zlua_newindex` 移出普通表头，复用 2 B 对齐空洞存侧表索引，仅真正密封/xLua 元表占用侧表槽并在 `luaH_free` 回收。
  - `Node` `40 B → 32 B`（`-20%`）：`TKey` 移除 `float z_`，栈/数组/`Node.i_val` 仍保持 0-GC 内联 `zvec2/zvec3`，罕见 `t[vec3]` 键在表侧透明装箱/拆箱（删除后 GC 保留按 VM 随机种子加盐的 64 位值指纹，且 `findindex` 活键优先两遍扫链，支持 `pairs()` 遍历中删除+GC 续遍历且零堆滞留）。
  - `ZLuaICSlot` `72 B → 64 B`（对齐 1 条 Cache Line）+ **热点阈值懒分配**：冷函数不分配 `zlua_ic`（0 B），分别独立统计真实函数调用（16 次）与循环回边（含数值 `for`、`while`、`repeat...until`、`for...in`，4 次）达到阈值后自动分配 IC；E2 中符合条件的整数 `for` 循环另需达到 `ZLUA_JIT_HOT_THRESHOLD`（64 次迭代）后才触发 Native JIT 编译。
  - `Proto.lineinfo` 改 Lua 5.4 风格 **1 B/指令差分压缩** + 稀疏绝对行号锚点，同时保持 `string.dump` / `load` 与标准 Lua 5.3.5 `.luac` 100% 二进制兼容。
  - **加载期长常量去重（41–256 B）**：仅在词法解析与字节码加载期对重复长字符串常量做弱缓存去重（不影响运行期 `LUAI_MAXSHORTLEN=40`，保留完整 `Proto.locvars` 调试变量名）。
- **新增 Lua 侧内存治理 API（`xlua.*`，全三引擎可用；D+ 为安全空操作）**：
  - `local freedProtos, freedBytes = xlua.trim_ic()`：切场景/切地图时安全回收所有非活跃函数的 `zlua_ic` 与对应 JIT 循环元数据（自动跳过主线程及全部活跃/挂起协程调用栈上的活跃 `Proto`，零 UAF）。
  - `local tbl, fixedCount = xlua.freeze(t [, recursive])`：对静态只读表执行 **Compact Freeze**（Level 1 精确裁剪数组尾部 `nil` 与空哈希表 + Level 2 0% 空槽紧缩哈希，非 2 的幂键数走 Lemire Fast-Range 定位且 `Table` 保持 64 B）并标记只读（任何写操作抛出 `attempt to modify frozen read-only table`）；基于 $O(V+E)$ 图封闭判定将强可达的 GC 封闭子图自动迁入 `g->fixedgc` 免扫描与清扫（迁入 `g->fixedgc` 的对象常驻直至 `LuaEnv.Dispose()` / `lua_close` 销毁 VM；仅经由弱表 `__mode` `k`/`v`/`kv` 弱边或 ephemeron 到达的对象保留只读但**不**迁入 `fixedgc`，维持原有弱引用自动回收语义）；对已冻结且已迁入 `fixedgc` 的表提供 O(1) 幂等早退。**注意**：Compact Freeze 会重排哈希桶以消除空槽，遵守 Lua 遍历契约——**不要在 `pairs`/`next` 遍历表 `t` 的过程中冻结（或递归触及）`t` 本身**，请在循环结束后于外部统一调用 `xlua.freeze_batch`。
  - `local frozen = xlua.is_frozen(t)`：O(1) 判定表是否已冻结（非表或 D+ 下返回 `false`，无需 `pcall` 探测）。
  - `local frozenTables, fixedCount = xlua.freeze_batch(listOfTables [, recursive])`：以单次线性 $O(V+E)$ 整批图闭合算法批量执行 Compact Freeze（与批次内父子根顺序完全无关，共享子图只扫描一次，非递归模式下未列入批次的子表仍保持可写，仅经弱边到达的子表不自动固定、显式列入批次或另有强路径时正常常驻），全程仅做 1 次 GC 周期收尾与 1 次 `g->allgc` 搬迁扫描，适合启动期批量冻结数百张配置表。
  - `local fixedCount = xlua.freeze_protos()`：将当前已加载的常驻脚本 `Proto` 及常量字符串迁入 `g->fixedgc` 免重复 GC 扫描。
  - `local stats = xlua.memory_stats()`：返回原生层精确分项内存统计表（全三引擎可用）：`total_bytes`、`proto_bytes`、`proto_count`、`ic_bytes`、`ic_proto_count`、`frozen_table_count`、`compact_frozen_table_count`、`fixedgc_count`、`slab_active`、`slab_count`、`slab_bytes`、`slab_used_blocks`（统计口径包含 `allgc`、`finobj` 存活对象与 `fixedgc` 常驻对象，不含待终结的 `tobefnz` 死亡对象；D+ 下无 IC 与表冻结功能，`ic_bytes`、`ic_proto_count`、`frozen_table_count`、`compact_frozen_table_count` 固定为 `0`）。
- **推荐三段式内存生命周期实践**：
  1. `onSceneUnloaded` 切场离场时调用 `xlua.trim_ic()`，回收上一场景残留的冷函数 IC；
  2. 首次进入主世界 `onSceneLoaded` 后调用 `xlua.freeze_protos()`（及启动期 `xlua.freeze_batch` 冻结静态只读配置表），降低常驻 Full GC 扫描停顿；
  3. 进场首帧与一次性初始化稳定后（例如延迟 2–3 秒）补调一次 `xlua.trim_ic()`，释放进场初始化期间生成的冷函数 `zlua_ic`。
- **离线字节码编译（`tools/xzluac.py`）**：
  - 匹配 ZLuaVM 5.3.5 与标准 Lua 5.3.5（D+/E1/E2 全平台 64 位通用），支持单文件与目录批量编译：
    `python -B tools/xzluac.py --src-dir <lua_dir> --dst-dir <luac_dir> --strip-locvars`
  - `--strip-locvars` 仅剥离局部调试变量表（文件与运行期 `Proto.locvars` 归零），完整保留 `source` 文件名与精确行号（ZLuaVM 加载期自动压缩为 `1 B/指令` 差分格式）；`-s` / `--strip-all` 剥离全部调试信息。
- **宿主页分配钩子（Unity `SwapHeap`）与 OpenResty 扩展**：
  - `native/xz_alloc.h` 暴露 `xzlua_set_page_allocator(xz_page_alloc_fn, xz_page_free_fn)` 与编译期宏 `XZ_PAGE_ALLOC` / `XZ_PAGE_FREE`，将全部 16 KiB Slab 页及 `>= 16 KiB` 大块分配按 16 KiB 对齐契约路由至宿主定制页分配器（如 Unity `IUnitySwapHeap` / `SwapHeapMapRaw`），每个 `lua_State` 在 `xzlua_newstate()` 时快照钩子对，互不串用。
  - 启用 `-DXZLUA_COMPAT_5_1` 时（对标 OpenResty `LuaJIT-2.1-20220411`），自动提供 `table.new`、`table.clear`、`table.isempty`、`table.isarray`、`table.nkeys`、`table.clone` 及其对应的 `require("table.*")` 预加载入口。
- **高级宿主编解码与类表代理扩展**：
  - `ObjectTranslator.OverridePushAndGetAndUpdate<IntPtr>(...)` 与 `ObjectTranslator.RegisterChecker(typeof(IntPtr), ...)` 双向支持自定义 `IntPtr` 编解码（读取、直接返回、`out IntPtr`、装箱 `object` 返回、`Global.Set<object>` 及动态委托桥均统一路由至自定义推送器，未定制时保持原生 `lightuserdata`；可空 `IntPtr?` 对 `nil` 保留原始零代价，仅对非 `lightuserdata` 真实转换施加代价 `7`）。
  - `ObjectTranslator.IsTableLikeUserdata`（默认 `null`，热路径 0 开销）支持宿主将非 C# 类表 `LUA_TUSERDATA` 代理（如二进制配置表 / FlatBuffers 代理）按 `__len` + 整数下标 `xlua_pgettable` / 可调用 `__pairs` 封送至 C# `byte[]`、`T[]`、`List<T>`、`Dictionary<K, V>` 与字段映射结构体/类（含 `GCOptimize` 结构体）。转换优先级明确为：显式 `RegisterCaster<T>` > `IsTableLikeUserdata` 代理字段/序列映射 > `RegisterPushAndGetAndUpdate<T>`（后者专司原生 C# `userdata` 与普通 Lua 表快速解包）。

---

## 历史分档组装与绑定规则（`0.2.1` – `0.2.13`）

Unity 2022.3.62f2，Win64 x64。历史版本中四个目录各自包含完整的 Runtime、Editor、模板、Lua 资源和一个插件，包名相同。工程无需另装腾讯 xLua。

| 选择 | 目录 | 用途 |
| --- | --- | --- |
| D | standard | 腾讯 xLua 原插件，对照托管开销 |
| D+ | bridge | 标准 Lua 5.3.5 与共享原生桥 |
| E1 | aot | ZLuaVM 解释器与共享原生桥 |
| E2 | jit | ZLuaVM 开启 JIT |

干净工程可把 `dist/0.2.9/upm/<目录>/com.xzlua.runtime` 复制到与 Assets 同级的 XZLua 目录。也可选同级的 `.tgz`。分别用 `file:../XZLua` 或 `file:../com.xzlua.runtime-0.2.9-jit.1.tgz` 作为 Packages/manifest.json 中 `com.xzlua.runtime` 的值。版本后缀根据目录变化。不要同时导入 Assets 版。依赖包名称与生成协议相同，切换引擎要一起换包和插件。

- 默认生成目录为 `Assets/XZLuaGenerated`，可用现有 GenPath 改到 Assets 内其他目录。干净项目在 Play 或构建前生成。未进入 Play 的编辑器脚本可使用 xLua 的动态入口。
- 业务程序集引用 `XZLua.Runtime`。若单独创建生成程序集，它需要引用 Runtime 和全部导出业务程序集。业务代码不引用生成程序集。导出类型还分布在 Assembly-CSharp 时，生成物也使用默认程序集。重名类型、旧协议和重复模块要先解决。
- 生成器只清理具有可校验所有权头的内容。编辑过的脚本、遗留手写 Wrap、同名插件或重复 GUID 会阻止直接迁移。旧配置使用内部成员、手工注册或私有模板时需要独立检查。

0.2.9 使用生成协议 2。生成索引现在依赖同版 Runtime 的 TypeKey 和共享字段布局。升级和回滚时请一起切换 Runtime、Editor 和插件，用目标版本重新生成绑定后再构建 Player。D 仍使用腾讯原插件。详见[本版测量与限制](../reports/demand/Results.md)。

0.2.6 沿用生成协议 2。D+、E1、E2 的插件新增 `xzlua_learn_route`，升级或回滚时必须把 Runtime 和插件一并替换。只更新托管代码可能在首次调用可选参数方法时找不到原生入口。D 继续使用腾讯原插件。详见[共享执行器和测试结果](../reports/direct/Results.md)。

0.2.5 沿用协议 2 和 0.2.4 的原生插件。[声明读取与接收者优化](../reports/compact/Results.md)通过托管程序集更新。升级时仍应使用同一版本的整包。四种模式的 Editor 和 Player 共用 LuaEnv 的增量回收逻辑。项目应定期调用 `env.Tick()`。默认 `env.GcOnGrowth` 为 true，Lua 堆增长时，Tick 可以执行终结回调，回调失败会抛出 LuaException。需要自行安排回收时，创建环境后设置 `env.GcOnGrowth = false`，仍应保留 Tick 以清理引用。StopGc 或 Lua 的 collectgarbage('stop') 暂停期间不会追加回收。详见 [Win64 内存与 GC](../reports/memory/Results.md)。

0.2.2 沿用 0.2.1 的生成协议 2，生成器仍使用最多四个输入槽。运行时在匹配与调用之间传递已检查的普通对象。自行继承 SignatureCalls 并直接实现 Invoke 的代码需要适配新增的只读 Inputs 参数。升级时保留旧工程，使用 `--from-dist` 指定旧包，在副本里重新生成全部绑定。只在核对旧包文件归属时接受协议 1。回到旧版请使用保留的旧工程及对应版本的工具。

## 迁移副本

关闭工程。使用 `tools/deploy.py` 创建一个新工程，保留原工程作为回滚点。部署前核对来源包和原有文件摘要。迁移工具保留业务文件和无关依赖，排除 Library、Temp、Logs、obj、.vs 和 .git，不复制链接目录。外部相对依赖需要先确认新目录中的位置。失败时废弃未完成副本，原工程不变。

~~~powershell
python -B tools/deploy.py E2 --project $source --out $new --dist dist/0.2.9/upm
python -B tools/deploy.py E2 --project $new --out $trial --dist $candidate --from-dist dist/0.2.9/upm --packed
python -B tools/deploy.py E2 --project $trial --out $back --dist dist/0.2.9/upm --from-dist $candidate
~~~

原版工程增加 `--stock`。含无校验头的腾讯生成物时，还要提供相同业务代码在干净原版项目里重新生成的 `--regenerated <Gen目录>`。工具逐文件核对。原有 XZLua 压缩包或 UPM 工程使用对应的 `--from-dist`，如更换引擎再指定 `--from-profile`。在新工程中重新生成并验证后才切换使用。已验证的迁移路径见[兼容记录](../reports/compatibility.json)。

## 来源与可重复升级

- [腾讯 xLua](../baselines/xlua.json) 与 [ZLua](../baselines/zlua.json) 目录保留锁定原始字节。打包时原样复制 ZLua 的 CodeWriter 和 ExtensionMethodUtil。ParamsArrayUtil 只抽取反射声明和展开上限，调整可见性以共用 Editor 和运行时。[ObjectRegistry.cs](../vendor/Code-Philosophy-ZLua/Runtime/Mono/Marshaling/ObjectRegistry.cs) 的 ObjectSlotRegistry 和 ObjectSlot 由 [upstream.py](../tools/upstream.py) 提取，保留原始分配、读取、注销逻辑。宿主、分页及原位替换见 [ObjectStorage.cs](../runtime/ObjectStorage.cs)。升级时校验提取边界、许可证和原文件摘要，再运行 test_shared、parity 与 retention。ByValPayloadPool 只参与独立的内存实验。原版 ZLua 的方法分组、生命周期统计和按环境注册设计在现有桥接中实现。VM 和原生 xLua 的逐文件来源与适配见[原生清单](../baselines/native.json)。ZLua 与 ZXLua 的来源单独登记。
- [补丁清单](../patches/rules.json)登记归属、验证和退役条件。更改上游不直接改 vendor。用完整的本地 Git 对象库读取指定提交，导出与锁定清单同一范围的文件，再按层重放、三方合并并重新生成补丁。发现冲突、上游已吸收的改动和缺失文件时停止自动升级。原生编译输入变化时另建插件目录。
- 试验版本不自动晋级。核对许可证、新文件、原生输入和差异，运行官方互调、双端差分、自动生成、规模和计时验收。确认后再成套更新锁定文件、源码、补丁和发布包。当前发布仍锁定 xLua v2.1.16。

以下命令在仓库根目录运行。所有工作目录使用 test 下的新路径，避免复用陈旧构建。默认拒绝 Windows C 盘工作区以防止空间耗尽（若在 C 盘 CI/本地开发机上运行，可显式设置环境变量 `XZLUA_ALLOW_C_DRIVE=1`）。$xlua 和 $zlua 分别指向包含目标提交的 Git 仓库。

~~~powershell
$run = Join-Path (Get-Location) ('test/run-' + (Get-Date -Format yyyyMMddHHmmss))
$env:TEMP = $env:TMP = $env:TMPDIR = (New-Item -ItemType Directory -Path "$run/tmp" -Force).FullName
python -B tools/sources.py
python -B tools/upm.py --work "$run/release"
$dist = "$run/release/dist"
python -B tools/sync.py xlua --checkout $xlua --ref v2.1.16 --work "$run/replay"
python -B tools/sync.py zlua --checkout $zlua --ref 53c47d025ab8005140623c429771083234f6bfbb --work "$run/zlua"
python -B tools/sync.py xlua --checkout $xlua --ref v2.1.16_with_silicon_support --work "$run/trial" --resolution upgrades/fe1c9f2/review.json --build --plugins "$run/release/plugins"
~~~

[升级演练](../tools/upgrade_check.py)用相同的腾讯测试项目逐步迁移、升级、回滚。它需要预先验证过的原版工程、独立重新生成的 Gen 目录和官方测试仓库。候选目录是上一步的 `$run/trial/dist`。候选版本只用于隔离工程。
