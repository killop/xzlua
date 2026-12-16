# XZLua 0.2.13 详细性能、内存与跨平台基准报告

本文档为 [README.md](README.md) 的配套完整基准明细，所有数据均来自 `0.2.13` 同批次真实构建产物与原始实测日志（[reports/aligned/](reports/aligned/Results.md)），并由 180 项自动化离线测试（`python -B -m unittest discover -s tools`）交叉校验。

## 测试环境与基线说明

- **引擎与工具链**：Unity `2022.3.62f2`（Win64 Editor Mono + Win64 Release IL2CPP，Minimal 裁剪）；MSVC x64；Android NDK `23.1.7779620`（API 21，ARM64 & x86_64）。
- **对照基线**：
  - `A`：腾讯原版 **xLua v2.1.16**（开启逐类型 Generate Code）。
  - `Z`：原版 **ZLua 1.2.0**（提交 `53c47d025ab8005140623c429771083234f6bfbb`）。
  - `D`：XZLua 共享 C# 绑定 + 腾讯原版标准 Lua 5.3.5 DLL（纯托管绑定对照组）。
  - `D+`：XZLua 共享 C# 绑定 + 标准 Lua 5.3.5 原生桥接（无内联向量、无 JIT）。
  - `E1`：XZLua 共享 C# 绑定 + ZLuaVM 解释器 + 字节码指令点 IC + 内联 `Vector2`/`Vector3`（无 JIT，全平台主力推荐）。
  - `E2`：XZLua 共享 C# 绑定 + ZLuaVM + 原生 x64/ARM64 JIT（PC/Android 极限性能档）。
- **执行纪律**：所有 Unity 进程均严格串行运行；每一轮计时均附带结果校验和 / 行为断言；所有统计默认采用多轮中位数与未舍入几何均值。

## 1. 1,200 帧游戏主循环长跑（P50 / P95 / P99 / P99.9 与 GC 停顿）

数据来源：[frametime.json](reports/aligned/frametime.json) · [frametime.csv](reports/aligned/frametime.csv) · [frametime.py](tools/frametime.py)

负载模拟真实游戏主循环：先预热 120 帧，再连续采集 1,200 帧。每帧包含 500 实体 ECS `Vector3` 坐标/速度更新（数组与 `List<Vector3>`）、100 轮 RPG 伤害计算/重载/字典加成、事件回调触发、每 200 帧突发创建并释放 200 个 C# 对象，并执行 `collectgarbage("step", 4)` 与 `LuaEnv.Tick()`。五档三轮交替执行取中位数，五档最终校验和精确一致（`checksum = 613225800`，`waves = 1320`）。

| 引擎 | P50 (ms) | P90 (ms) | P95 (ms) | P99 (ms) | P99.9 (ms) | Max (ms) | 稳态帧分配上限 | 1,200 帧稳态总分配 | 托管 GC 次数 | GC 最大停顿 (ms) | Lua 堆区间 (KiB) | ABI 自检掩码 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 0.5208 | 0.5459 | 0.6030 | 0.9003 | 1.0088 | 1.0276 | 4,800 B | 5,731,200 B | 46 | 1.0102 | 102–282 | — |
| ZLua 1.2.0 (`Z`) | 0.1626 | 0.1831 | 0.2148 | 0.2861 | 0.3846 | 0.5743 | 4,800 B | 5,731,200 B | 84 | 0.5743 | 107–329 | — |
| **0.2.13 `D+`** | 0.1410 | 0.2592 | 0.2684 | 0.3326 | 0.5588 | 0.6795 | 0 B | 0 B | 0 | 0.0000 | 264–541 | `0x1FF` (511) |
| **0.2.13 `E1`** | 0.0198 | 0.0205 | 0.0214 | 0.0347 | 0.0760 | 0.0799 | 0 B | 0 B | 0 | 0.0000 | 140–179 | `0x1FF` (511) |
| **0.2.13 `E2`** | 0.0110 | 0.0115 | 0.0120 | 0.0249 | 0.0685 | 0.0792 | 0 B | 0 B | 0 | 0.0000 | 140–179 | `0x1FF` (511) |

- **相对 ZLua 1.2.0**：`E1` P50 快 **8.2×**、P99 低 **8.2×**、P99.9 低 **5.1×**；`E2` P50 快 **14.8×**、P99 低 **11.5×**、P99.9 低 **5.6×**；ZLua 稳态持续产生 `4,800 B/帧`（1,200 帧累计 `5.73 MB`）导致 `84` 次 GC 停顿，而 `D+`/`E1`/`E2` 全部严格 **`0 B` 稳态分配、`0` 次 GC 停顿**。
- **相对 xLua 2.1.16**：`E1` P99 低 **25.9×**，`E2` P99 低 **36.2×**，xLua 全程触发 `46` 次 GC 停顿（最大 `1.0102 ms`）。

## 2. 11 项共同绑定操作逐项对标（对原版 ZLua 1.2.0 与 xLua 2.1.16）

数据来源：[ops.json](reports/aligned/ops.json) · [vs-Z.csv](reports/aligned/vs-Z.csv) · [vs-A.csv](reports/aligned/vs-A.csv) · [binding_bench.py](tools/binding_bench.py)

同轮交替运行 `A` / `Z` / `D+` / `E1` / `E2`，每批 20,000 次，每进程 5 批取中位数；IL2CPP Player 10 轮、Editor Mono 5 轮，开启严格门控 `--all-profiles --require-zlua D+ E1 E2`。倍数 = 基准耗时 / 候选耗时（`> 1.00×` 表示快于基准）。

### 2.1 对标原版 ZLua 1.2.0（`Z = 1.000×`）

| 操作 | `D+` Player | `E1` Player | `E2` Player | `D+` Editor | `E1` Editor | `E2` Editor |
|---|---:|---:|---:|---:|---:|---:|
| 字段读 (`field`) | 1.1131× | **1.8232×** | 1.8468× | 1.5300× | **1.5346×** | 1.4866× |
| 字段写 (`setField`) | 1.3073× | **2.0167×** | 2.0369× | 1.3065× | **1.2585×** | 1.2417× |
| 属性读 (`property`) | 1.0995× | **1.7907×** | 1.8228× | 1.3949× | **1.3908×** | 1.3141× |
| 属性写 (`setProperty`) | 1.3293× | **1.9632×** | 2.0212× | 1.1028× | **1.0526×** | 1.0176× |
| 打包结构体访问 (`packed`) | 1.0349× | **1.3588×** | 1.3598× | 2.8577× | **2.3470×** | 2.3335× |
| 实例方法 (`method`) | 1.1822× | **1.2490×** | 1.2461× | 1.3892× | **1.1766×** | 1.1336× |
| 缓存委托/函数 (`cached`) | 1.3405× | **1.2201×** | 1.2229× | 1.2373× | **1.2142×** | 1.2029× |
| 重载决议 (`overload`) | 1.8347× | **1.9594×** | 1.9836× | 14.1250× | **12.0595×** | 11.7707× |
| 默认参数 (`optional`) | 1.4850× | **1.6057×** | 1.6995× | 1.4220× | **1.2078×** | 1.1879× |
| 可变参数 (`params`) | 2.0386× | **2.1772×** | 2.1703× | 3.7259× | **3.5845×** | 3.5644× |
| 数值重载排序 (`ranked`) | 2.0796× | **2.2425×** | 2.3346× | 11.7841× | **10.6374×** | 10.6227× |
| **几何均值（达标数）** | **1.399× (11/11)** | **1.728× (11/11)** | **1.756× (11/11)** | **2.371× (11/11)** | **2.179× (11/11)** | **2.133× (11/11)** |

### 2.2 对标原版 xLua 2.1.16（`A = 1.000×`）

| 操作 | `Z` Player | `D+` Player | `E1` Player | `E2` Player | `Z` Editor | `D+` Editor | `E1` Editor | `E2` Editor |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 字段读 (`field`) | 2.1910× | 2.4387× | **3.9947×** | 4.0465× | 0.4031× | 0.6168× | **0.6187×** | 0.5993× |
| 字段写 (`setField`) | 1.6910× | 2.2107× | **3.4102×** | 3.4444× | 0.4863× | 0.6353× | **0.6120×** | 0.6038× |
| 属性读 (`property`) | 2.1968× | 2.4154× | **3.9336×** | 4.0043× | 0.4102× | 0.5722× | **0.5705×** | 0.5390× |
| 属性写 (`setProperty`) | 1.7012× | 2.2615× | **3.3399×** | 3.4386× | 0.4836× | 0.5333× | **0.5091×** | 0.4921× |
| 打包结构体访问 (`packed`) | 2.0334× | 2.1043× | **2.7629×** | 2.7649× | 0.3652× | 1.0436× | **0.8571×** | 0.8522× |
| 实例方法 (`method`) | 1.5107× | 1.7859× | **1.8868×** | 1.8825× | 0.4550× | 0.6321× | **0.5354×** | 0.5158× |
| 缓存委托/函数 (`cached`) | 1.1399× | 1.5279× | **1.3908×** | 1.3939× | 0.4420× | 0.5469× | **0.5367×** | 0.5317× |
| 重载决议 (`overload`) | 1.0679× | 1.9592× | **2.0924×** | 2.1182× | 0.0455× | 0.6424× | **0.5485×** | 0.5353× |
| 默认参数 (`optional`) | 1.1844× | 1.7589× | **1.9018×** | 2.0129× | 0.4662× | 0.6629× | **0.5631×** | 0.5538× |
| 可变参数 (`params`) | 1.3207× | 2.6923× | **2.8753×** | 2.8662× | 0.1048× | 0.3904× | **0.3756×** | 0.3735× |
| 数值重载排序 (`ranked`) | 0.9348× | 1.9440× | **2.0962×** | 2.1823× | 0.0338× | 0.3988× | **0.3600×** | 0.3595× |
| **几何均值** | 1.482× | **2.074×** | **2.561×** | **2.603×** | 0.248× | **0.587×** | **0.540×** | **0.528×** |

## 3. 60 项 xLua 兼容调用逐项明细（Scale60 & GC60）

数据来源：[Scale60.csv](reports/aligned/Scale60.csv) · [GC60.csv](reports/aligned/GC60.csv) · [scale60.json](reports/aligned/scale60.json) · [batches.json](reports/aligned/batches.json)

每项在每个进程内采集 5 批取中位数，再取 3 轮独立进程中位数；速度倍数以原版 xLua（`A`）为 `1.000×`，GC 分配取 3 轮所有批次的最大值（IL2CPP 单位为字节 `B`，Editor 单位为托管分配事件数）。

### 3.1 综合汇总

| 模式 | IL2CPP 几何均值 | IL2CPP 胜出数 | IL2CPP 最低单项 | IL2CPP 零分配 | Editor 几何均值 | Editor 零分配 |
|---|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 1.000× | 60/60 | 1.000× | 50/60 | 1.000× | 50/60 |
| `D` (纯托管对照) | 0.899× | 19/60 | 0.457× | 59/60 | 0.825× | 59/60 |
| **`D+`** | 2.769× | 60/60 | 1.053× | 60/60 | 1.029× | 60/60 |
| **`E1`** | 5.606× | 60/60 | 1.002× | 60/60 | 1.177× | 60/60 |
| **`E2`** | 15.464× | 60/60 | 1.073× | 60/60 | 1.450× | 60/60 |

### 3.2 全部 60 项逐项速度与分配表

<details>
<summary>展开查看 60 项完整逐项对比（IL2CPP Player 倍数 / 分配字节，Editor Mono 分配事件）</summary>

| # | 场景 | `D+` Player | `E1` Player | `E2` Player | `A` GC (B) | `D+`/`E1`/`E2` Player GC (B) | `D+`/`E1`/`E2` Editor GC (ev) |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | 实例整数字段读 | 4.446× | 11.142× | 273.696× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 2 | 实例整数字段写 | 4.000× | 9.967× | 218.080× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 3 | 实例整数属性读 | 4.132× | 11.116× | 292.045× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 4 | 实例整数属性写 | 3.645× | 9.503× | 204.120× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 5 | 短字符串字段读 | 3.665× | 13.803× | 14.098× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 6 | 静态整数字段读 | 1.155× | 8.416× | 190.500× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 7 | 经命名空间读静态字段 | 1.094× | 3.970× | 215.739× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 8 | Vector3 字段读 | 1.726× | 21.171× | 265.474× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 9 | Vector3 三参数构造 | 2.362× | 11.795× | 241.803× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 10 | Vector3 加法 | 3.576× | 32.426× | 1191.650× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 11 | Vector3 实例方法 | 1.566× | 7.519× | 20.909× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 12 | Transform.position 写后读 | 1.696× | 3.427× | 3.438× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 13 | 自定义 Vec3 字段读 | 2.370× | 3.945× | 3.915× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 14 | 自定义 Vec3 构造 | 1.620× | 2.520× | 2.607× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 15 | 自定义 Vec3 加法 | 3.390× | 3.872× | 3.770× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 16 | 自定义 Vec3 实例方法 | 1.679× | 1.963× | 1.951× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 17 | 双整数实例方法 | 2.315× | 3.573× | 19.277× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 18 | 对象参数 | 3.492× | 5.470× | 26.957× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 19 | 短字符串参数 | 6.316× | 10.679× | 10.074× | 64,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 20 | 双整数静态方法 | 1.459× | 1.815× | 8.604× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 21 | 整数重载 | 2.571× | 3.808× | 16.539× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 22 | 含 out 参数的方法 | 2.086× | 2.064× | 2.082× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 23 | 数组固定下标读写 | 3.957× | 18.072× | 526.511× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 24 | List 固定下标读 | 3.492× | 24.733× | 345.213× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 25 | 字典固定键读 | 2.215× | 3.037× | 4.268× | 32,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 26 | 订阅与退订 | 1.271× | 1.304× | 1.462× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 27 | 事件回调 | 1.809× | 1.899× | 1.713× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 28 | 双整数委托 | 1.377× | 1.523× | 6.837× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 29 | Vector3 委托 | 1.415× | 3.652× | 13.329× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 30 | 自定义 Vec3 委托 | 1.053× | 1.147× | 1.140× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 31 | 字符串委托 | 3.708× | 3.965× | 3.448× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 32 | LuaTable 读整数 | 25.676× | 24.407× | 26.168× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 33 | LuaTable 写整数 | 22.102× | 22.693× | 23.283× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 34 | LuaFunction 双整数调用 | 6.617× | 7.270× | 20.784× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 35 | 接口代理 | 4.154× | 4.160× | 3.897× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 36 | 整数运算 | 1.139× | 1.143× | 16.868× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 37 | 浮点运算 | 1.284× | 1.002× | 2.050× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 38 | 递归 Fib(24) | 1.107× | 1.062× | 1.073× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 39 | 千实体位置更新 | 3.233× | 50.483× | 650.927× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 40 | RPG 单次伤害 | 3.740× | 6.158× | 6.261× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 41 | 两个实例交替读字段 | 3.815× | 5.222× | 5.304× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 42 | 字段与属性串联读写 | 4.813× | 13.230× | 549.348× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 43 | 复用方法并显式传入实例 | 1.790× | 2.578× | 2.523× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 44 | 整数与字符串交替重载 | 2.739× | 3.573× | 3.427× | 24,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 45 | out 结果传入下一次调用 | 2.547× | 3.048× | 2.897× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 46 | 四个汉字传入 C# | 4.585× | 8.452× | 26.666× | 48,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 47 | 128 个短字符串轮换 | 3.904× | 5.470× | 5.125× | 48,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 48 | 中英文字符串字段交替写读 | 3.110× | 8.779× | 9.170× | 40,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 49 | 128 字节字符串传入 C# | 15.311× | 26.174× | 24.200× | 288,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 50 | 数组循环下标写读 | 3.805× | 15.966× | 128.339× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 51 | List 循环下标写读 | 3.783× | 20.826× | 177.022× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 52 | 字典四键轮换读 | 2.148× | 2.754× | 2.835× | 40,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 53 | 字典已有键写后读 | 2.207× | 2.598× | 2.599× | 64,000 | 0 / 0 / 0 | 0 / 0 / 0 |
| 54 | Vector3 加法、调用与分量求和 | 3.627× | 19.610× | 20.212× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 55 | 自定义 Vec3 加法、调用与分量求和 | 3.526× | 4.100× | 4.126× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 56 | 修改位置分量并回写复读 | 1.770× | 4.054× | 3.973× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 57 | 单次事件触发四个监听器 | 1.457× | 1.456× | 1.290× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 58 | 事件回调中再调 C# | 1.974× | 2.480× | 2.227× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 59 | 筛选千实体位置 | 1.841× | 22.677× | 21.722× | 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| 60 | 20 次伤害含字典加成 | 3.175× | 4.637× | 4.364× | 122,880 | 0 / 0 / 0 | 0 / 0 / 0 |

</details>

## 4. 千类型（1,000 类）内存、包体体积、冷启动与跨帧泄漏审计

数据来源：[comparison.json](reports/aligned/comparison.json) · [sizes.json](reports/aligned/sizes.json) · [scale.json](reports/aligned/scale.json) · [scale-E1.json](reports/aligned/scale-E1.json) · [after.json](reports/aligned/after.json) · [after-E1.json](reports/aligned/after-E1.json)

### 4.1 4 路 D3D11 实机同机回放（1,000 类 × 18 方法 + 1 字段 + 1 事件，3 轮中位数）

| 引擎 | 触达类数 | Managed 增量 | Private 增量 | Lua 堆增量 | Peak Working Set | Peak Commit |
|---|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 0 | +0.000 MiB | +0.000 MiB | +0.000 MiB | 101.074 MiB | 220.137 MiB |
| ZLua 1.2.0 (`Z`) | 0 | +0.000 MiB | +0.000 MiB | +0.000 MiB | 92.250 MiB | 217.086 MiB |
| **`D+`** | 0 | +0.000 MiB | +0.000 MiB | +0.000 MiB | 93.039 MiB | 216.336 MiB |
| **`E1`** | 0 | +0.000 MiB | +0.000 MiB | +0.000 MiB | 92.969 MiB | 217.945 MiB |
| xLua (`A`) | 50 | +0.027 MiB | +0.488 MiB | +0.206 MiB | 102.621 MiB | 218.480 MiB |
| ZLua 1.2.0 (`Z`) | 50 | +0.000 MiB | +0.312 MiB | +0.281 MiB | 93.281 MiB | 218.004 MiB |
| **`D+`** | 50 | +0.000 MiB | +0.113 MiB | +0.099 MiB | 94.402 MiB | 218.648 MiB |
| **`E1`** | 50 | +0.000 MiB | +0.023 MiB | +0.149 MiB | 94.426 MiB | 216.551 MiB |
| xLua (`A`) | 1000 | +0.289 MiB | +5.844 MiB | +4.087 MiB | 118.477 MiB | 225.133 MiB |
| ZLua 1.2.0 (`Z`) | 1000 | +0.000 MiB | +11.406 MiB | +5.439 MiB | 108.715 MiB | 228.570 MiB |
| **`D+`** | 1000 | +0.000 MiB | +3.156 MiB | +1.958 MiB | 98.820 MiB | 221.195 MiB |
| **`E1`** | 1000 | +0.000 MiB | +3.875 MiB | +2.892 MiB | 99.359 MiB | 221.910 MiB |

### 4.2 千类型包体、代码段与 IL2CPP AOT 产物

| 产物 | `GameAssembly.dll` | `.text` + `il2cpp` + 插件代码段 | `global-metadata.dat` | 原生插件 (`xlua.dll`) | 整包 Player | 生成 `.cs` 文件 / 大小 |
|---|---:|---:|---:|---:|---:|---:|
| xLua (`A`) | 21.472 MiB (22,515,200 B) | 16.848 MiB | 5,280,408 B | 525,824 B | 63.776 MiB | 1,005 / 20935.1 KiB |
| ZLua 1.2.0 (`Z`) | 8.629 MiB (9,048,576 B) | 5.615 MiB | 3,123,288 B | — (内嵌) | 48.188 MiB | — |
| **0.2.13 `D+`** | 8.378 MiB (8,784,896 B) | 5.655 MiB | 3,272,560 B | 328,192 B | 48.402 MiB | 6 / 370.8 KiB |
| **0.2.13 `E1`** | 8.378 MiB (8,784,896 B) | 5.702 MiB | 3,272,560 B | 381,952 B | 48.453 MiB | 6 / 370.8 KiB |

- IL2CPP AOT 泛型实例：`D+` 与 `E1` 完全相同（`GenericInstTable = 1154`，`GenericMethodFunctions = 7277`，`MethodSpecTable = 9190`，逐类型布局定义 `layoutDefinitions = 0`）。

### 4.3 千类型冷启动与 20,000 对象驻留/释放

| 指标 | `D+` | `E1` | 说明 |
|---|---:|---:|---|
| 首次展开 1 个类型 (`one`) | 0.006 ms | 0.015 ms | 托管字段绑定数均为 `0`（直达原生布局） |
| 首次展开全部 1,000 类型 (`spread`) | 6.119 ms | 7.274 ms | 单帧（`< 10 ms`）内完成千类型首次发现与绑定 |
| 20,000 次热调用 (`repeat`) | 0.217 ms | 0.261 ms | 全走原生直调路径 |
| 注册 1,000 类托管堆增量 (`registered`) | +0 KiB | +0 KiB | 零托管元数据常驻 |
| 峰值持有 20,000 实例 (`many`) | +1564 KiB | +1564 KiB | 原生槽池无托管字典膨胀 |
| 释放 20,000 实例回落 (`settled`) | +8 KiB | +4 KiB | 空页回收、反向索引收缩 |

### 4.4 跨帧生命周期与所有者审计（Player & Editor）

- **数据来源**：`D+`（[lifetime-D+.json](reports/aligned/lifetime-D+.json) · [audit-D+.json](reports/aligned/audit-D+.json) · [editor-D+.json](reports/aligned/editor-D+.json)）与 `E1`（[lifetime-E1.json](reports/aligned/lifetime-E1.json) · [audit-E1.json](reports/aligned/audit-E1.json) · [editor-E1.json](reports/aligned/editor-E1.json)）。
- **结果**：`D+` 与 `E1` 在 Player 与 Editor 的 `fixed` 和 `grow` 两种增长模式下，18 项原生释放记账全部平衡、54 项弱引用归零（`weak[3] == 0`），退出主栈跨帧至 `post2` 后残留绑定计划数 `plans = 0`、活跃所有者 `owners = []`。

## 5. 五端跨平台 ABI、TRC 合规与 PS5 静态构建实证

数据来源：[cross_abi.json](reports/aligned/cross_abi.json) · [arm64_verify.py](tools/arm64_verify.py) · [cross-platform.md](docs/cross-platform.md)

| 引擎 | Android ARM64 (`libxlua.so`) | AAPCS64 HFA (`s0–s2`) / POD12 (`x0–x2`) | System V AMD64 (`libxlua.so`) | SysV SSE (`xmm0–xmm1`) / POD12 (`rsi/rdx`) | 动态依赖 (`DT_NEEDED`) |
|---|---:|:---:|---:|:---:|---|
| `D+` (`bridge`) | 607,056 B (592.8 KiB) | 通过 / 通过 | 631,704 B (616.9 KiB) | 通过 / 通过 | `libc.so, libdl.so, libm.so` |
| `E1` (`aot`) | 657,392 B (642.0 KiB) | 通过 / 通过 | 681,440 B (665.5 KiB) | 通过 / 通过 | `libc.so, libdl.so, libm.so` |
| `E2` (`jit`) | 742,704 B (725.3 KiB) | 通过 / 通过 | 789,920 B (771.4 KiB) | 通过 / 通过 | `libc.so, libdl.so, libm.so` |

- **W^X 禁 JIT 守卫**：`ios-arm64 --jit` 与 `ps5 --jit` 均在构建入口与 `platform.h` 编译期 `#error` 拦截（`iosJitGuardRejected = true`，`ps5JitGuardRejected = true`）。
- **PS5 `__PROSPERO__` 静态链接校验**：零 `<dlfcn.h>` / `dlopen` / `dlsym`（`ps5NoDlfcnVerified = true`）、不强依赖 `mono_gc_register_root`（`ps5NoHardMonoGcRootVerified = true`）、静态表绑定 `59` 个 `il2cpp_*` 符号。
- **iOS App Store & PS5 TRC 合规无 Socket 校验**：`arm64`/`x86_64` 的 `bridge`/`aot` 构建经 `llvm-nm -u` 确认零 `popen`/`pclose`/`system`/`tmpnam`/`mkstemp`/`tmpfile`/`dlopen`/`luaopen_socket_core`/`luaopen_mime_core` 符号引用。

## 6. 契约一致性与官方互调测试

- **8 宿主 × 809 项差分契约（[parity.json](reports/aligned/parity.json)）**：`D` / `D+` / `E1` / `E2` ×（Editor Mono + Win64 IL2CPP Player）全部 809 项观测 0 差异，双环境隔离 `storageEnvironments == 2`。
- **动态注册探针（[registration.json](reports/aligned/registration.json)）**：`A` / `D+` / `E1` 在 Editor 与 Player 双端全部通过 `registration-ok|12|20`。
- **上游源码投影校验（[upstream.json](reports/aligned/upstream.json)）**：4 份绑定输入从 ZLua 1.2.0 提交 `53c47d025ab8005140623c429771083234f6bfbb` 完整重建核对。
- **腾讯 xLua 273 项官方互调测试（[Interop.md](reports/Interop.md)）**：覆盖 Editor Mono 与 Win64 IL2CPP 主线程及协程，全部通过。

## 7. 本地构建与复现命令

所有本地临时构建与实测工程默认存放于被 `.gitignore` 忽略的 `test/` 目录，发布包产物存放于 `dist/` 目录（可随时从源码重建）。

```powershell
# 1. 运行全部 180 项离线回归测试（无需 Unity，约 5 秒）
python -B -m unittest discover -s tools -t tools

# 2. 构建指定引擎的 Win64 原生插件与 Assets 目录
python -B tools/package.py test\export\standard --engine standard
python -B tools/package.py test\export\bridge   --engine bridge
python -B tools/package.py test\export\aot      --engine aot
python -B tools/package.py test\export\jit      --engine jit

# 3. 打包完整 UPM 分发目录（支持 --overlay 合入 iOS / macOS / PS5 插件）
python -B tools/upm.py --work test\release

# 4. 跨平台 ARM64 / System V AMD64 / PS5 / TRC 离线交叉编译与反汇编验证（需 Android NDK）
python -B tools/arm64_verify.py --work test\cross_abi

# 5. 复现 Unity 双端契约、1,200 帧 P99、Scale60/GC60 与 11-op 对标（需 Unity 2022.3.62f2）
$unity = "<path-to-Unity.exe>"
python -B tools/parity.py all --dist test\release\dist --work test\parity --unity $unity
python -B tools/frametime.py --dist test\release\dist --work test\frametime --unity $unity
python -B tools/binding_bench.py --all-profiles --player-runs 10 --editor-runs 5 --require-zlua D+ E1 E2 --dist test\release\dist --work test\ops --unity $unity
```

## 8. 历史版本验收记录

| 版本 | 主题 | 完整报告 |
|---|---|---|
| **0.2.13** | 三档 60/60 全零分配对齐、1,200 帧稳态严格 0 B、运行时熔断开关、E1 千类型全量验证 | [reports/aligned/Results.md](reports/aligned/Results.md) |
| 0.2.12 | 五端跨平台兼容（Windows / macOS / Android / iOS / PS5）、TRC/PS5 合规与 UPM 多平台插件 | [reports/platforms/Results.md](reports/platforms/Results.md) |
| 0.2.11 | 全零分配收口、D+ `packed` 提速、Android/iOS ARM64 ABI 与 1,200 帧 P99 回归 | [reports/portable/Results.md](reports/portable/Results.md) |
| 0.2.10 | 原生对象存储、IL2CPP 懒类型发现与精简 Player | [reports/native/Results.md](reports/native/Results.md) |
| 0.2.9 | 类型注册、托管堆与调用对照 | [reports/demand/Results.md](reports/demand/Results.md) |
| 0.2.8 | 对象存储、千类型内存与跨模式验证 | [reports/shared/Results.md](reports/shared/Results.md) |
| 0.2.7 | 代码体积、进程峰值与 GC | [reports/lean/Results.md](reports/lean/Results.md) |
| 0.2.6 | 原版 ZLua 直接对照 | [reports/direct/Results.md](reports/direct/Results.md) |
| 0.2.5 | 千类型与接收者内存 | [reports/compact/Results.md](reports/compact/Results.md) |
| 0.2.4 | 按需绑定与进程峰值 | [reports/slots/Results.md](reports/slots/Results.md) |
| 0.2.3 | IL2CPP 内存与增量 GC 步进 | [reports/memory/Results.md](reports/memory/Results.md) |
| 0.2.2 | 调用参数复用 | [reports/inputs/Results.md](reports/inputs/Results.md) |
| 0.2.1 | 共享绑定与 ZLua 实测 / 万类型扩展性 / 官方 273 项互调 | [reports/binding/Results.md](reports/binding/Results.md) · [Scale.md](reports/Scale.md) · [Interop.md](reports/Interop.md) |
