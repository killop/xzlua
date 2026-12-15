# XZLua · Win64 实验版

基于腾讯 xLua v2.1.16 的可安装 Unity 实现。运行时采用原版 LuaEnv、ObjectTranslator、注册表和委托桥，改造了方法选择、共享签名执行、字段绑定和事件清理。标准 Lua 5.3.5 可以使用上游插件，也可以和 ZLuaVM 共用原生桥接。用 GCOptimize 打包的自定义结构体可以直接读写受支持的基础字段，原有构造函数、运算符和别名语义保留。

**状态**　[第十六轮性能验收](reports/Dispatch.md) · [第十五轮记录](reports/Wide.md) · [腾讯 xLua、ZXLua、XZLua 的 60 项实测](reports/Bench60.md) · [离线交互报告](reports/Bench60.html) · [计划和验收条件](PLAN.md) · [实测性能](reports/Win64.md) · [第十四轮共享访问器与打包值](reports/Access.md) · [第十三轮标准 Lua 与共享桥接](reports/Bridge.md) · [第十二轮与 ZXLua 的性能对照](reports/Text.md) · [第十一轮](reports/Signatures.md) · [第十轮](reports/Records.md) · [第九轮](reports/Lookup.md) · [第八轮](reports/Comparison.md) · [第七轮](reports/Throughput.md) · [第六轮](reports/Parity.md) · [第三至五轮](reports/Migration.md) · [前三轮对照](reports/Iterations.md) · [执行路径证据](reports/validation.json) · [高裁剪实测](reports/high.json) · [完整 8 轮记录](reports/bench.json)。这批产物用于 Win64 验证，未批准替换原工程。

本轮以腾讯 xLua 为 1.00×，标准桥接、AOT、JIT 的 60 项综合速度分别为 2.50×、5.68×、15.67×，每项在 8 轮中都快于 xLua。原插件组为 0.88×，保留为托管绑定对照。三个原生版本均通过同模式 ZXLua 的预算检查，AOT 的短字符串字段读取仍有告警。

## 使用

A 是启用逐类型生成的原版 xLua。C0 是原 ZXLua 在标准 Lua 下的普通分发。C1 和 C2 是原 ZXLua 搭配 ZLuaVM，分别关闭和开启 Native JIT。

从旧版升级时先执行 **XLua → Clear Generated Code**，成套更新脚本与插件，随后重新生成。新脚本需要插件提供统一的打包字段访问器 `xzlua_packed_accessor`，不能与旧版原生桥接混用。

四个本地产物在 `dist` 目录。每个压缩包提供一套 Assets，应用时选择其中一个。在独立 Unity 2022.3.62f2 工程中导入，避免与已有 XLua 或同名插件共存。用 LuaCallCSharp 声明需要为其保留签名的类型，用 CSharpCallLua 声明所需的委托和接口，用 GCOptimize 指定可打包值类型。执行 Unity 菜单 **XLua → Generate Code**，再构建 Win64 IL2CPP。

| 构建 | 用途 | 本地包 |
| --- | --- | --- |
| D | 标准 Lua，使用上游 Win64 插件 | [标准版](dist/XZLua-Win64-standard.zip) |
| D+ | 标准 Lua 5.3.5，加共享原生桥接，不启用内联向量或 JIT | [桥接版](dist/XZLua-Win64-bridge.zip) |
| E1 | ZLuaVM，Native JIT 关闭 | [AOT](dist/XZLua-Win64-aot.zip) |
| E2 | ZLuaVM，Native JIT 开启 | [JIT](dist/XZLua-Win64-jit.zip) |

压缩包是可重建产物，未纳入 Git。新检出可在仓库根目录用以下命令生成同一源码的 Assets。标准版直接使用固定 DLL，另三个配置需要安装 MSVC x64 和 Windows SDK。每次使用不同的空输出目录。

```powershell
python -B tools/package.py C:\xz-export\standard --engine standard
python -B tools/package.py C:\xz-export\bridge --engine bridge
python -B tools/package.py C:\xz-export\aot --engine aot
python -B tools/package.py C:\xz-export\jit --engine jit
```

```csharp
using (var env = new XLua.LuaEnv())
{
    object[] result = env.DoString("local a=CS.UnityEngine.Vector3(1,2,3) return a.x");
    UnityEngine.Debug.Log(result[0]);
}
```

### 调用约定

- [绑定入口](runtime/Binding.cs) 在注册时保存候选，首次调用时按方法组准备转换器和开放委托。未使用的方法组无需这部分开销，首次调用会承担准备成本。单候选和多候选经过相同的参数检查。整数标签且值在 Int32 范围时优先 int，小数和超出该范围的输入优先 double，其次 float。同分保留上游候选顺序。固定参数数量先过滤不可能的候选，只有多个候选可能消费当前栈时才比较转换代价。这是本次采用的兼容取舍，原版将样例小数算成 0，候选返回 3.75。没有为全部数值类型重定优先级。
- [生成器](runtime/Editor/SignatureGenerator.cs) 输出共享的开放委托签名以及可直接访问的字段、构造函数和事件绑定。生成文件仍随成员清单变化。支持最多三个输入槽，含实例接收者。闭合泛型可以保留开放委托。单键非字符串索引器接入方法选择流程。实例方法的一个输入加一个纯 out 参数在有返回值时可用强类型双返回。可选参数、params、ref、其他 out 及无法绑定的签名使用原反射调用，重入时隔离参数帧。执行后不重试。
- [转换和表操作](patches/003-shared-codecs.patch) 缓存与环境无关的基础读写委托。decimal 和自定义类型仍按 ObjectTranslator 隔离。四种配置共用短 ASCII 字符串编码与 UTF-8 回退。LuaTable 读取普通键时先检查已有值，缺键仍通过原受保护的元方法查找。键和路径的读写在退出时恢复栈顶，包括 nil 转值类型失败和元方法异常。
- [事件](runtime/EventPlan.cs) 使用相同的委托转换器，每个 ObjectTranslator 独立持有弱订阅记录。原生桥接的事件调用在进入业务前核对对象池槽位和委托桥，订阅、退订和清理仍走同一托管入口。可显式调用 `env.DetachEvents()`，无参 Dispose 也会清理。外部存储的自定义事件可以实现 `XLua.ILuaEventSource` 提供列表。宿主持有的委托仍受 xLua 的关闭约束，不提供 ZXLua 的全局换域 API。
- D+、E1 和 E2 通过[布局适配](native/Layout.cs)将当前环境已注册的字段、自动属性和受支持的索引器交给共享原生层。D+ 按 xLua 的查找顺序读取当前成员表并复用 Lua 5.3 调用栈，E1、E2 使用 ZLuaVM 的内联缓存。受限方法签名在托管层选中并成功调用后才能发布。解释器和机器码使用相同的调用目标、参数范围和异常出口。详见[绑定与回退](docs/binding.md)。
- **向量兼容性**　D、D+ 保留 xLua 的向量别名语义。E1、E2 的 UnityEngine.Vector2 和 Vector3 在启用生成的紧凑读写器时按值复制。Lua 中执行 `local b=a; b.x=9` 后，内联模式的 `a.x` 保持原值。依赖原版别名行为的项目应定义 `XZLUA_BOXED_VECTORS` 后重新编译。正式计时采用默认内联模式。
- 在 Unity 2022.3 Win64 IL2CPP 以外，或启用 HOTFIX_ENABLE 时，托管对象字段和方法不使用直接地址。UnityEngine.Object 的字段不走偏移访问。Transform 的 Vector3 属性仍调用真实的 getter 和 setter。精确封闭的 `Dictionary<string,int>` 索引读写调用已选定的实际访问器。运行时仍需 xLua 原有的线程约束。
- **字符串身份**　四个版本的强类型方法和字段输入都允许复用当前环境内不超过 256 字节的字符串，包括中文。缓存按需占用有上限的 Lua 引用和 CLR 句柄，详见[生命周期](docs/binding.md)。需要每次转换都创建新对象的代码可定义 `XZLUA_FRESH_STRINGS`，正式计时采用默认复用策略。
- **自定义结构体**　生成的 CopyByValue 布局与 IL2CPP 元数据一致时，三浮点结构体可以直接调用真实构造器、静态二元方法和实例方法。结果仍为独立的 xLua 打包值。Lua 本地别名、元表替换和自定义终结器继续生效。
- 验证覆盖 Win64 的 Minimal 和 High 裁剪。移动设备、业务补丁或长期内存趋势尚未验证。Editor 和 High Development Player 的分配事件及净堆差值不能证明非开发版 Player 零分配。

## 复现实测

运行环境为 Windows x64、Python 3.12、Git、Unity 2022.3.62f2 和 MSVC x64。控制组与新实现在不同目录。原仓库只提供锁定提交的 Git 对象。

```powershell
$unity = 'D:\Program Files\FunPlus\Hub\Editor\2022.3.62f2-aaa333cb2893\Editor\Unity.exe'
$base = 'C:\xr-controls'
$product = 'C:\xr-candidate'
python -B tools/freeze.py --restore D:\workspace\zxlua "$base\baseline"
if ($LASTEXITCODE) { throw 'baseline' }
python -B tools/native.py "$product\bridge" --standard
if ($LASTEXITCODE) { throw 'standard bridge' }
python -B tools/probe_vm.py "$product\bridge\xlua.dll" --standard
if ($LASTEXITCODE) { throw 'standard bridge probe' }
python -B tools/native.py "$product\aot"
if ($LASTEXITCODE) { throw 'AOT' }
python -B tools/native.py "$product\jit" --jit
if ($LASTEXITCODE) { throw 'JIT' }
python -B tools/probe_vm.py "$product\aot\xlua.dll"
if ($LASTEXITCODE) { throw 'AOT probe' }
python -B tools/probe_vm.py "$product\jit\xlua.dll" --jit
if ($LASTEXITCODE) { throw 'JIT probe' }
foreach ($group in 'A','C0','C1','C2') {
    python -B tools/matrix.py $group --work $base --unity $unity
    if ($LASTEXITCODE) { throw $group }
}
foreach ($group in 'D','D+','E1','E2') {
    python -B tools/matrix.py $group --work $product --unity $unity --probe
    if ($LASTEXITCODE) { throw $group }
    python -B tools/matrix.py $group --work $product --unity $unity
    if ($LASTEXITCODE) { throw $group }
}
python -B tools/deliver.py $product dist
if ($LASTEXITCODE) { throw 'validation' }
python -B tools/race.py $base $product C:\xr-results
```

`race.py` 在结果齐全且逐项全部胜出时返回 0，有任一平局或落后则保存报告并返回 2。输出目录需为新目录。使用 `python -B -m unittest discover -s tools -p 'test_*.py'` 可离线回放已提交结果。历史对照见 [P0 首轮](reports/P0.md)。

### 从压缩包重新构建

下列命令从 `dist` 的四个包分别新建 High 裁剪的独立工程，核对压缩包和 Player 内的插件摘要。带 `--gc` 的工程打开 Development 记录 GC.Alloc。该组只用于分配事件核验，不计入性能对照。

```powershell
foreach ($group in 'D','D+','E1','E2') {
    python -B tools/qualify.py $group --work C:\xr-verify --unity $unity
    if ($LASTEXITCODE) { throw $group }
    python -B tools/qualify.py $group --work C:\xr-verify --unity $unity --gc
    if ($LASTEXITCODE) { throw $group }
    if ($group -in 'E1','E2') {
        python -B tools/qualify.py $group --work C:\xr-verify --unity $unity --boxed
        if ($LASTEXITCODE) { throw $group }
    }
}
```

带 `--boxed` 的两组工程独立验证向量别名和内联路径关闭。核对 16 份负载校验文件、64 份计时文件、四份压缩包、插件和十个高裁剪二进制后，生成独立报告。出现平局或落后仍返回 2，记录保留。

```powershell
python -B tools/evidence.py C:\xr-results dist C:\xr-verify C:\xr-report
```

<a id="bench60"></a>

### 60 项对照与腾讯 xLua

[完整表](reports/Bench60.md)和[倍数 CSV](reports/Bench60-speed.csv)按用例列出 8 个版本，默认腾讯 xLua 为 1.00×。速度倍数等于 xLua 的中位耗时除以该版本的中位耗时，越大越快。综合倍数取各项的等权几何平均。[逐轮 CSV](reports/Bench60.csv)保留原始耗时和耗时比。下载或打开本地 [Bench60.html](reports/Bench60.html) 可切换基准、选择原 40 项或新增 20 项、按类别查看和筛选落后项。腾讯 xLua 使用开启逐类型代码生成的 A 组。D 使用同一上游 DLL 配合 XZLua 绑定。

先完成上述构建和 `tools/race.py` 计时。若严格逐项全胜未通过，脚本会返回 2 并保存完整的 `bench.json`。出现构建错误或缺失结果时应先修复。使用同一批 Player、原 40 项结果目录及原始日志继续运行。

```powershell
python -B -X utf8 tools/extended.py $base $product C:\xr-results
if ($LASTEXITCODE) { throw 'extended workloads' }
python -B -X utf8 tools/bench60.py C:\xr-results\bench60.json --out C:\xr-comparison
if ($LASTEXITCODE) { throw '60-case report' }
```

[新增脚本](extras/extended.lua)使用现有的 `-verifyWorkloads` 入口。每个版本再运行 8 个进程，每个用例在预热后计时 5 次。跨版本固定循环次数，按 Stopwatch 的真实频率换算。20 项共 6,400 个计时样本，每份结果必须通过数值断言。新测试不改变原 40 项的工作量和验收条件。两套分别运行，新增用例只补充 Lua 发起的调用和游戏负载。C# 主动调用 Lua 的测试仍为原组 #28–35。计时结束后，脚本在同一批候选 Player 中单独执行[输入与回收检查](extras/verify_inputs.lua)，校验 8,192 个键、128 次完整 GC、协程、重载及打包字段写入。

离线复现时在仓库根目录执行 `python -B -X utf8 tools/bench60.py` 即可从[本轮数据](reports/bench60.json)重新生成 HTML、Markdown 和 CSV。`reports/bench.json` 是同批次的原 40 项结果。生成报告时加上 `--check D+ E1 E2` 会对这三个版本按[计划第 5 节](PLAN.md)检查全部 60 项预算，超限时保存报告并返回 2。也可加入 D 检查上游插件对照。

`--beat-xlua D+ E1 E2` 独立检查这三个版本能否逐项超过腾讯 xLua。每项都比较八轮的中位耗时，平局也会返回 2，显示时的舍入不影响结果。两项检查可一起执行。

```powershell
python -B -X utf8 tools/bench60.py --check D+ E1 E2 --beat-xlua D+ E1 E2
```

## 最初的 P0 对照

需要 Windows x64、Python 3.12、Git、Unity 2022.3.62f2、Windows IL2CPP 构建支持及本机 C++ 工具链。在本仓库根目录执行。工作目录使用仓库外的短路径，每次全量构建选择新目录。旧仓库仅需可读取 [锁定提交](baselines/zxlua.json) 的 Git 对象，工作区当前内容不参与恢复。

```powershell
$unity = 'D:\Program Files\FunPlus\Hub\Editor\2022.3.62f2-aaa333cb2893\Editor\Unity.exe'
$work = 'C:\xz-replay'
python -B -X utf8 tools/upstream.py
if ($LASTEXITCODE) { throw 'upstream' }
python -B -X utf8 tools/freeze.py --restore D:\workspace\zxlua "$work\baseline"
if ($LASTEXITCODE) { throw 'baseline' }
foreach ($profile in 'A','B','B1','C0','C1','C2') {
    python -B -X utf8 tools/p0.py $profile --work $work --unity $unity
    if ($LASTEXITCODE) { throw $profile }
}
python -B -X utf8 tools/report.py --work $work --out "$work\p0.json"
if ($LASTEXITCODE) { throw 'report' }
python -B -X utf8 tools/test_p0.py -v
```

- `tools/test_p0.py` 可单独运行。它核对已提交的 10 条运行记录、上游文件、B1 补丁和报告负例，无需 Unity。
- 各组目录包含独立 project、bin、各阶段日志和耗时文件。C 组分别拥有自己的 package 和 IL2CPP 数据。生成及构建日志只留在工作目录。已有成功安装的工程可用 `--step finish` 重跑生成至 Player，`--step player` 只重跑现有二进制。正式对照从空目录开始。
- 每次报告从磁盘核对固定输入、安装开关、结果数量和预期差异。已登记的原版差异仍显示在输出中。计时、二进制摘要及构建产物大小随构建而变。报告脚本不执行发布验收。
- 本轮工作目录为 `C:\xzlua-run`。保留首轮试跑目录 `C:\xzlua-p0` 用于定位安装和测量差异。Git 内的 [原始记录](reports/p0.json) 包含结果和摘要，不含 Unity 工程缓存或完整 Player。

## 来源和复原

[腾讯 xLua v2.1.16](https://github.com/Tencent/xLua/tree/v2.1.16) 固定到 `e961a93675468fb402acbe34e42d4f559c89fc46`。仅引入 [清单](baselines/xlua.json) 中的源码、资源、Win64 插件、元文件和 [上游许可证](vendor/Tencent-xLua/LICENSE.TXT)。工具按 Git 原始字节校验。B1 补丁仅应用到其临时项目。

D+ 从同一 xLua 提交的 [Lua 5.3.5 源码](vendor/lua-5.3.5)构建，排除独立命令行入口。编译前按[源码清单](baselines/lua53.json)验证摘要，在构建目录生成配置头和带有[打包值终结检查](native/finalizer.h)与[文本弱键清理](native/standard_hooks.h)的回收器。D+ 保留标准 Lua 解释器、指令格式与回收队列。D 继续使用上游预编译插件，作为对照。

现有 ZXLua 对照固定到 `36385f975020b0196109441da81f17b7ab2ac6e4` 加 36 项已跟踪改动和 5 项新增验收材料及测试。归档 [zxlua-overlay.zip](baselines/zxlua-overlay.zip) 包含二进制补丁和变更文件的实际字节。其余文件从该提交读取。恢复后检查全部 869 个文件及原工程生产指纹。初次冻结命令为 `python -B -X utf8 tools/freeze.py D:\workspace\zxlua <新的外部目录>`，只有工作区仍与锁文件相符时才可重新冻结。
