# 从源码组装和升级 XZLua

## 使用同一套绑定

Unity 2022.3.62f2，Win64 x64。选择一项。四个目录各自包含完整的 Runtime、Editor、模板、Lua 资源和一个插件，包名相同。工程无需另装腾讯 xLua。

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

以下命令在仓库根目录运行。所有工作目录使用 test 下的新路径，避免复用陈旧构建。测试目录必须在仓库内，不能通过目录联接落到 C 盘。$xlua 和 $zlua 分别指向包含目标提交的 Git 仓库。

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
