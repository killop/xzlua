# XZLua 0.2.9 后续任务 · 缩小 D+ 与原版 ZLua 的内存和体积差距

**请直接在 `D:\workspace\xzlua` 定位、修改、复测。优先解决 IL2CPP 托管常驻内存，其次是 Player 体积和千类型首次访问耗时。** 先读 [0.2.9 实测报告](reports/demand/Results.md) 和 [架构约定](PLAN.md)。相邻的 `D:\workspace\zxlua` 仅用于读取上游历史，不要在那里改产品。保留工作区已有修改，不覆盖旧包、基线和原始报告。

## 一、要解决的三个问题

Win64，Unity 2022.3.62f2，IL2CPP Release，Minimal 裁剪。D+ 使用标准 Lua 5.3.5 和共享桥。对手是 Code Philosophy **原版 ZLua 1.2.0**，提交 `53c47d025ab8005140623c429771083234f6bfbb`。腾讯 xLua v2.1.16 另作兼容和性能对照。

| 问题 | D+ 0.2.8 | D+ 0.2.9 | 原版 ZLua | 优化目标 |
|---|---:|---:|---:|---|
| 触达千类型、热调用并回收后的托管增量 | 796 KiB | 568 KiB | 0 KiB | 查清每项常驻成本，向 0 收敛 |
| 持有 5 万实例时的托管增量 | 5,316 KiB | 5,088 KiB | 1,564 KiB | 缩小存活对象管理成本 |
| 释放这批实例并再次回收后的托管增量 | 768 KiB | 544 KiB | 0 KiB | 确认哪些持有关系仍有必要 |
| 完整 Player | 49.572 MiB | 49.523 MiB | 48.188 MiB | 缩小 1.335 MiB 差额 |
| 首次展开剩余 999 个类型 | 40.131 ms | 43.294 ms | 本轮未对照 | 至少恢复至 0.2.8 同负载水平 |

**P0 · 把 568 KiB 和 544 KiB 分别归因。** [千类型进程数据](reports/demand/comparison.json) 使用 D3D11，1280 × 720。1,000 类，每类 18 个普通方法、1 个字段、1 个事件。每进程算 `repeat − empty`，取三个进程的中位数。[对象压力探针](reports/demand/after.json) 用独立无图形工程，按 `normal` 三轮分别减各自的 `empty`。不能把这两个结果相减，也不能直接把 544 KiB 判为泄漏。

压力探针只查找 1,000 个类型时已增加 **380 KiB**，逐类构造并调用后是 **604 KiB**，释放 1,000 个实例后为 **608 KiB**，5 万实例释放后为 **544 KiB**。优先拆解类型查找和首次绑定产生的持有关系，另测每个存活对象的成本。建议逐层记录类型对象及名称、注册表容量、反向索引、对象槽页、回调槽和声明数组，并对照关闭环境前后。每次只改变一项，记录实际节省与转移到原生侧的字节。上述分量尚未逐一归因。

[原版压力历史样本](reports/shared/zlua.json) 在压力消退后为 0 KiB，显式反射全部类型和成员后为 1,472 KiB。0 表示强制回收后的托管净增量为零。还要同时测累计分配、原生内存和整进程峰值。0.2.9 目前的工作集峰值为 **103.930 MiB**，原版为 **108.922 MiB**，提交峰值分别为 **223.180 / 230.199 MiB**。避免通过提前预热、移动空环境采样点、增加强制回收或把成本转到原生侧来制造零增量。

**P1 · 按文件和代码段定位体积。** [原始字节数](reports/demand/sizes.json) 中，完整 Player 差 **1,399,908 字节**。其中 GameAssembly.dll 多 727,040 字节，global-metadata.dat 多 337,460 字节，D+ 单独携带 xlua.dll 325,632 字节，余下 9,776 字节。ZLua 原生代码的链接方式不同，不能把插件大小当作可直接删除的成本。检查实际保留的泛型实例、重复签名入口、委托桥和裁剪根。代码段属于对应二进制，不能再加一次。两边保持相同业务声明、功能、构建与裁剪设置。

**P1 · 首次访问退化约 7.9%。** 对照 [新版](reports/demand/scale.json) 与 [旧版](reports/shared/scale.json) 的 `runs.player["1000"]`，按 `stages.spread.ticks / frequency` 换算毫秒。第一类已单独访问，spread 计时覆盖后续 999 类。分别量化类型键构造、元数据遍历、签名查找、Lua 表发布和首次调用。热态 10,000 次调用从 0.321 ms 降至 0.289 ms，需保留这部分收益。

## 二、源码入口和已做的工作

- 原版 `ZLua~/zlua-runtime/mt/TypeRegistry.cpp` 用 `Il2CppClass*` 索引 Lua 类型表引用。`ZLua~/zlua-runtime/marshal/ObjectRegistry.cpp` 用原生槽数组向 IL2CPP 注册 GC 根。两者依赖静态宿主状态。用下面的只读命令查看，哈希见 [referenceOnly](reports/demand/upstream.json)。
- XZLua 已直接复用 [ZLua 托管 ObjectSlotRegistry](vendor/Code-Philosophy-ZLua/Runtime/Mono/Marshaling/ObjectRegistry.cs)。[提取和打包](tools/upstream.py) 与 [升级重放](tools/sync.py) 共用提取逻辑。原始源文件保持不改，兼容差异放在独立适配层。优先采用可重放的上游源码，自研路径需给出兼容性或实测依据。
- [对象存储](runtime/ObjectStorage.cs) 已合并每个环境的加载标记、Lua 引用和原生布局。[Tick 维护](runtime/LuaGcPacing.cs) 配合回收空页和缩减反向索引。继续检查 [类型声明](runtime/MethodCatalog.cs)、[回调槽](runtime/CallbackSlots.cs)、[类型键](runtime/SignatureCalls.cs)、[签名生成](runtime/Editor/SignatureGenerator.cs) 和 [原生布局](native/Layout.cs)。xLua 的适配在 [补丁清单](patches/rules.json) 中，勿直接修改发行包。
- 已试过运行时再构造泛型，额外节省约 70 KiB，但引入新的反射路径。偏向体积的编译参数曾让插件缩小约 64 KiB，同时让 11 项调用均值下降约 17%。两项均未采用。不要为了单个测试另写一套 Editor 或 Player 语义。

```powershell
Set-Location -LiteralPath 'D:\workspace\xzlua'
$rev = '53c47d025ab8005140623c429771083234f6bfbb'
git -C ..\zxlua show "$($rev):ZLua~/zlua-runtime/mt/TypeRegistry.cpp"
git -C ..\zxlua show "$($rev):ZLua~/zlua-runtime/marshal/ObjectRegistry.cpp"
```

## 三、复测入口

**所有测试、构建、临时文件和缓存都放在 `D:\workspace\xzlua\test` 下。禁止在 C 盘、`D:\tmp` 或盘符根目录跑测试。Unity 串行执行。** 沿用 [工作目录检查](tools/workdirs.py)。以下命令按需分段执行，命令失败先停下查日志。先用旧包重现，再用候选源码打出的新包复测，分别使用新的 `$run`。

```powershell
Set-Location -LiteralPath 'D:\workspace\xzlua'
$unity = 'D:\Program Files\FunPlus\Hub\Editor\2022.3.62f2-aaa333cb2893\Editor\Unity.exe'
$run = Join-Path $PWD ('test\gap-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$env:TEMP = $env:TMP = $env:TMPDIR = Join-Path $run 'tmp'
$env:LOCALAPPDATA = Join-Path $PWD 'test\cache\local'
$env:APPDATA = Join-Path $PWD 'test\cache\roaming'
$env:XDG_CACHE_HOME = Join-Path $PWD 'test\cache\xdg'
New-Item -ItemType Directory -Path $env:TEMP,$env:LOCALAPPDATA,$env:APPDATA,$env:XDG_CACHE_HOME -Force | Out-Null
$dist = (Resolve-Path 'dist\0.2.9\upm').Path
# 测候选时在新 $run 中启用以下两行
# python -B tools/upm.py --work "$run\package"
# $dist = (Resolve-Path "$run\package\dist").Path
python -B tools/retention.py D+ --work "$run\hold" --unity $unity --dist $dist
python -B tools/retention.py Z --work "$run\holdZ" --unity $unity --checkout ..\zxlua
python -B tools/scale.py D+ --size 1000 --hosts player --runs 3 --work "$run\scale" --unity $unity --dist $dist
```

当前机器已有两套对照 Player。若已清理，使用 `tools/scale_reference.py` 分别构建 A 和 Z，传入 `--size 1000 --runs 3 --unity $unity --work "$run\refs"`，将下方路径替换为对应的新目录。

```powershell
python -B reports/zlua-memory/replay.py --work "$run\graphics" --xlua test/mem33/types/A --zlua test/source28/original/Z --dplus "$run\scale\D+"
python -B tools/parity.py all --work "$run\parity" --unity $unity --dist $dist
foreach ($g in 'A','D+') {
    python -B tools/registration.py $g --work "$run\reg" --unity $unity --dist $dist
    if ($LASTEXITCODE -ne 0) { throw "Registration failed $g" }
}
foreach ($g in 'A','D','D+','E1','E2','measure') {
    python -B tools/scale_bench.py $g --work "$run\bench" --unity $unity --dist $dist --runs 3
    if ($LASTEXITCODE -ne 0) { throw "Benchmark failed $g" }
}
python -B -m unittest discover -s tools
```

11 项共同操作用 [binding_bench.py](tools/binding_bench.py) 的 `build / measure / comparison`。同轮轮换原版 ZLua、xLua、0.2.9 和候选包，Player 10 轮、Editor 5 轮。命令行默认 `measure` 的比较组不含旧版 D+，对照旧包时给 `measure` 显式传入两套 D+ 工程及各自发行目录。保留每轮原始值和构建哈希。现有 0.2.9 工程在 `test/batch45/release`，可优先复用通过校验的基线。

## 四、验收与交付

1. 给出三个问题的改前、改后、原版对照及可复现命令。若仍有残差，列出证实的归属、尚未解释的部分和代价。禁止删功能、修改基线或放宽断言换成绩。
2. 保持同一套类型身份、数值转换、重载选择、异常、引用所有权和回滚规则。验证双环境隔离、重入、存活槽号、回调释放和跨帧残留。不要把 ZLua 的进程级注册表直接用于多个 LuaEnv。
3. 以 [现有契约](reports/demand/parity.json) 的 4 模式 × 2 宿主 × 809 项零差异、[类型注册对照](reports/demand/registration.json) 和 150 项离线测试为起点。新增验证应能覆盖改动涉及的共享规则。离线测试只核对已存证据，不能替代新包实测。
4. D+ 对 [原版 ZLua 的 11 项](reports/demand/vs-Z.csv) 两端均为 11/11，几何平均 IL2CPP 1.369×、Editor 2.500×。对 [xLua 的 60 项](reports/demand/Scale60.csv) 分别为 2.749×（60/60）和 1.081×（25/60）。两套负载分开报告。保留 [GC 逐批数据](reports/demand/batches.json)，D+ Player 零分配 59/60，Editor 58/60。小幅波动用同轮复测判断。
5. 交付源码、回归测试、经验证的候选包和独立报告。报告注明构建环境、样本数、原始 JSON/CSV 路径及与 0.2.9 的逐项变化。若修改上游输入，重放升级检查并保留许可证。
