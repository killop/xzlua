# 原版 ZLua 与 xLua 的 Unity 进程内存

Unity 2022.3.62f2，Windows x64 IL2CPP Release，Minimal 裁剪，Direct3D 11，RTX 4070，1280 × 720。三组分别为[腾讯 xLua v2.1.16](../../baselines/xlua.json)、[原版 ZLua 1.2.0](../../baselines/zlua.json) 和 [XZLua 0.2.5 D+](../compact/Results.md)。ZLua 取自上游提交 `53c47d0`，未使用 ZXLua 工作区的实现。独立 Player 在启动时运行同步测试，无游戏资产和持续画面渲染。每档三次新进程，轮换启动顺序，串行执行。

## 1. 复跑原有千类型工程

[27 次进程记录](comparison.json)复用已验收的 [xLua](../memory/dplus/types.json)、[ZLua](../binding/scale.json) 和 [D+](../compact/scale.json) 二进制。核对 GameAssembly 摘要、业务类型声明、各家探针和构建配置。每个类型有字段、事件和 18 个普通方法。实际使用时构造实例，调一次 Move0 并读字段，再对第一个实例调用 20,000 次。未触达时只开环境。

工作集峰值覆盖进程启动至退出前 Windows 记录的最高驻留量。提交峰值和工作集峰值可能出现在不同时刻，两者不可相加。后三列按同一进程热调用后减去该进程空环境的读数，再取三次中位数。各阶段都执行回收。单位 MiB，先计算后舍入。

| 触达类型 | 版本 | 工作集峰值 | 提交峰值 | 热调用后私有提交 | 私有提交增量 | 托管堆增量 | Lua 堆增量 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 0 | xLua | 102.12 | 218.99 | 218.28 | 0.00 | 0.00 | 0.00 |
| 0 | ZLua | 92.45 | 219.26 | 218.48 | 0.00 | 0.00 | 0.00 |
| 0 | D+ | 95.60 | 218.73 | 217.49 | 0.00 | 0.00 | 0.00 |
| 50 | xLua | 102.66 | 220.52 | 220.21 | 0.34 | 0.03 | 0.21 |
| 50 | ZLua | 93.13 | 217.07 | 216.09 | 0.28 | 0.00 | 0.28 |
| 50 | D+ | 98.99 | 221.45 | 221.17 | 2.66 | 0.29 | 0.21 |
| 1000 | xLua | 118.34 | 223.57 | 223.57 | 5.79 | 0.29 | 4.09 |
| 1000 | ZLua | 108.70 | 229.16 | 228.20 | 11.36 | 0.00 | 5.44 |
| 1000 | D+ | 120.38 | 234.93 | 233.70 | 16.71 | 4.37 | 4.21 |

- ZLua 在千类型下比 xLua 少 9.64 MiB 工作集峰值，空环境时就少 9.67 MiB。按独立档位中位数相减，触达千类型后两者的峰值都多了约 16.2 MiB。这个结果不支持把 9.64 MiB 都归因于绑定更省。
- ZLua 千类型的私有提交增量多 5.57 MiB，约为 xLua 的 1.96 倍。Lua 堆增量多 1.35 MiB，托管堆增量少 0.29 MiB。托管增量显示 0.00 只说明回收后的读数没有可见增长，不能据此判断运行中没有分配。
- D+ 相比 ZLua 在托管堆上多增 4.37 MiB，Lua 堆的增量较低。D+ 比 xLua 高出的开销有一部分来自按需建立的托管方法计划和强类型执行器。另见[关闭执行器的诊断对照](../compact/Results.md)。托管堆、Lua 堆、进程提交和驻留不是互斥分类，不把差额直接当成某个内存池的大小。

## 2. 代码和数据页面的实际驻留

三套 Player 各自重新构建，使用字节相同的[进程探针](MemoryStudy.cs.txt)和相同的业务声明。以下来自[第二批 36 次独立启动](study.json)。以当前进程的模块地址范围调用 `K32QueryWorkingSetEx`，统计有效驻留页面。DLL 映像包括代码和数据，也可能包含共享页。各列是检查点读数，不是第一批的全程峰值。Lua 两次完整回收后进行托管回收。首次测空环境前已预热读取接口。

| 阶段 | 版本 | 工作集 | GameAssembly 映像 | xlua.dll 映像 | UnityPlayer 映像 | 私有提交 | Lua 堆 | 托管堆 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 空环境 | xLua | 100.82 | 4.89 | 0.32 | 9.19 | 218.42 | 0.05 | 0.88 |
| 空环境 | ZLua | 91.47 | 3.92 | 0.00 | 9.26 | 215.95 | 0.04 | 0.29 |
| 空环境 | D+ | 94.01 | 4.58 | 0.24 | 9.19 | 217.12 | 0.05 | 0.47 |
| 千类型热调用后 | xLua | 118.74 | 14.40 | 0.35 | 9.19 | 224.33 | 4.14 | 1.17 |
| 千类型热调用后 | ZLua | 107.67 | 4.05 | 0.00 | 9.26 | 227.36 | 5.49 | 0.29 |
| 千类型热调用后 | D+ | 120.55 | 5.48 | 0.25 | 9.19 | 234.53 | 4.26 | 4.82 |

千类型热调用后，ZLua 的工作集低 11.07 MiB。单看 GameAssembly 映像就低 10.35 MiB，另有 xLua 插件 0.35 MiB。此时 ZLua 的私有提交量反而高 3.03 MiB。空环境时两者工作集已经相差 9.36 MiB，当时 GameAssembly 差距只有 0.98 MiB。本次只细分了表中三个模块，无法把其他启动常驻页全部归因到包装代码。

按同一进程的空环境到热调用后计算，xLua、ZLua、D+ 工作集分别增加 17.92、16.20、26.47 MiB，GameAssembly 驻留分别增加 9.50、0.13、0.91 MiB。三者的私有提交分别增加 5.91、11.38、18.23 MiB。这也说明 D+ 虽然减少了包装代码，但托管执行器、反射与运行时绑定仍有成本。

第一批 Player 的 GameAssembly.dll 文件大小分别为 21.47、8.63、10.16 MiB，global-metadata.dat 为 5.04、2.98、3.47 MiB。文件体积不能直接当成内存。xLua 生成了 1,000 个 Actor 包装文件，每个类将 Move0 等方法注册到对应包装函数。ZLua 走原生元数据绑定，未加载独立的 xlua.dll。

上游 `ZLua~/zlua-runtime/mt/MetaBinding.cpp` 的 `RegisterMethodGroup` 和 `CreateDirectMethodClosureRef` 负责登记方法、准备调用上下文并生成 Lua 闭包。`CreateMethodMarshalCtx` 复用按方法缓存的描述，`utils/LuaMetadataAlloc.cpp` 使用初始 1 MiB 的进程级内存池。这能解释为什么 ZLua 的托管堆较小，运行时仍需要额外原生和 Lua 资源。未分别计量每个 C++ 分配器，不能把全部私有提交增量归入该池。

## 3. 只改变 Lua 常驻表大小

另开进程，不触达业务类型。按顺序填充 1,048,576 或 4,194,304 个整数键值，对表长与末项断言。表仍可达时完整回收并读数，置空后再次完整回收。峰值截至持表时，增量按同一个进程的空环境计算。这里没有混合互调循环，不能和旧版混合业务常驻表的节省比例直接比较。

| 表目标 MiB | 版本 | Lua 堆增量 | 工作集增量 | 私有提交增量 | 截至持表时工作集峰值 | 释放后私有提交增量 |
|---:|---|---:|---:|---:|---:|---:|
| 16 | xLua | 16.00 | 16.77 | 16.80 | 117.79 | 0.76 |
| 16 | ZLua | 16.00 | 16.77 | 16.80 | 108.41 | 0.76 |
| 16 | D+ | 16.00 | 16.98 | 17.03 | 110.93 | 0.99 |
| 64 | xLua | 64.00 | 64.77 | 64.89 | 165.62 | 0.76 |
| 64 | ZLua | 64.00 | 64.77 | 64.89 | 156.30 | 0.76 |
| 64 | D+ | 64.00 | 65.00 | 65.12 | 159.07 | 0.99 |

纯数组用例中，ZLua 和 xLua 新增的 Lua 堆、工作集和私有提交在显示精度内相同。两者各三次的 64 MiB 表都新增 65,536 KiB Lua 堆。D+ 在这个场景没有明显优势。[此前的 47.45%](../compact/Results.md)是 D+ 相对 xLua 在常驻表叠加一万轮混合互调时的工作集峰值降幅，不能解释成表本身小了 47.45%，也没有测出 ZLua 在那套混合互调中的成绩。

## 边界和复测

原版 ZLua 使用 LuaAppDomain，xLua 系列使用 LuaEnv，模块入口不同。ZLua 的 Reset 需要在后续帧应用，不提供与 LuaEnv.Dispose 对等的立即关闭操作，所以对照止于双方都能测量的阶段。释放一张表与关闭运行时是两个不同的操作。所有测量都不包含独立显存。

用 D 盘项目下的新 test 子目录运行。`$unity` 指向 Unity.exe，`$checkout` 指向包含锁定上游提交的本地 ZLua 仓库。第一批复测需要给 [replay.py](replay.py) 提供带 scale.json 的三套构建目录。第二批由 [study.py](study.py) 完成构建和测量。

```powershell
python -B tools/scale_reference.py A --work test/ref-ax --unity $unity --size 1000 --runs 3
python -B tools/scale_reference.py Z --work test/ref-ax --unity $unity --checkout $checkout --size 1000 --runs 3
python -B tools/scale.py D+ --work test/ref-d --dist dist/0.2.5/upm --unity $unity --size 1000 --hosts player --runs 3
python -B reports/zlua-memory/replay.py --work test/ref-compare --xlua test/ref-ax/A --zlua test/ref-ax/Z --dplus test/ref-d/D+
python -B reports/zlua-memory/study.py --work test/ref-pages --unity $unity --checkout $checkout --dist dist/0.2.5/upm
```
