# XZLua 主线交接 · 四个核心目标与 Unity Package 交付计划

2026-12-15 · 工作目录 `D:\workspace\xzlua`。本文汇总 BTW 决策、实施顺序、验收条件和两轮完整问答。**本次交付为计划文档，UPM 安装、升级工具与跨程序集生成方案尚待主线实现和验证。**

## 1. 四个核心架构目标

按用户截图原文保留顺序。

1. **双端语义统一。**
2. **高性能、低 GC。**
3. **超大型项目规模可控。**
4. **上游源码可持续同步。**

Unity Package 是这四个目标的交付方式。业务方安装一个 XZLua 包，继续使用 `using XLua`、`LuaEnv`、`LuaTable`、`LuaFunction`、`CS.xxx` 和现有导出配置。包独立升级，业务类型及其生成文件由项目拥有。保持公共 API 和已有兼容约定，具体业务补丁、内部 API、程序集限定名称等需要逐项核对。

| 目标 | 实现约束 | 通过的证据 |
|---|---|---|
| 双端语义统一 | 共用候选顺序、数值和空值转换、参数布局、引用所有权与错误契约。后端只决定如何执行 | D、D+、E1、E2 各跑 Editor Mono 与 Win64 IL2CPP。核对值、类型、重载、异常副作用、栈和引用。确认快路径实际命中，覆盖取消优化后的通用路径 |
| 高性能、低 GC | 注册和能力探测尽量在初始化或首次使用执行，普通调用不新增每次分配、反射扫描和额外参数数组 | 同机比较打包前后 60 项速度和 GC，按 xLua = 1.00× 逐项给出结果。另报启动、首次调用、预热后分配和原生留存，沿用已有预算 |
| 超大型项目规模可控 | 相同布局复用执行逻辑，真实类型和重载歧义保留。按需建立环境绑定，控制生成体积与程序集重编译范围 | 固定与混合布局，区分类型触达和成员触达。对比生成时间、编译时间、包体、元数据、常驻内存、关域后留存，记录测量上限 |
| 上游源码可持续同步 | 来源、版本、补丁、适配点、许可证和行为差异均可追溯。升级候选与发布基线隔离 | 可从锁定输入重建，能还原上游和本地差异。新版本能在隔离目录完成升级演练、测试和回滚，失败保留原发布版本 |

### 与前两份计划的关系

- [大规模绑定与双端一致性](HANDOFF-binding-scale.md) 记录签名归一化、按需绑定、跨端验证、C++ 生成的决策条件及前十轮问答。
- [原版 ZLua 的八项借鉴设计](HANDOFF-zlua-lessons.md) 记录元数据复用、资源归属、诊断、重载分组及后续问答。
- 本文补充上游升级和交付边界。结合 [主计划](PLAN.md)、[README](README.md)、[绑定约定](docs/binding.md) 和最新报告执行。已有工作先查验再复用，避免为了调整目录再造一套运行时或生成器。

## 2. 接手时的实际基线

| 已核对的现状 | 对实施的影响 |
|---|---|
| [upstream.py](tools/upstream.py) 和 [xlua.json](baselines/xlua.json) 锁定腾讯 xLua v2.1.16 的源码子集及 Win64 插件。[package.py](tools/package.py) 在隔离树应用补丁，再装入 XZLua 运行时 | 保留锁定、校验、隔离组装能力。目前 `dist/auto` 的四个 ZIP 交付 Assets 树，尚未验证 UPM |
| 讨论时统计，7 个补丁共涉及 17 个不同上游文件，7 个文件被多份补丁修改。`ObjectTranslator.cs` 涉及 5 份，`MethodWarpsCache.cs` 和 `Utils.cs` 各 4 份 | 先整理这些接口的职责和版本依赖。D 不装原生布局补丁，D+、E1、E2 安装，需分别重放 |
| 本地 XZLua 与 ZXLua 的 VM 目录按相对路径对比，所选 68 个 C/C++ 源文件中 50 个在统一换行后内容相同，18 个有差异 | 这组数字是工作区快照，不代表原版 ZLua 的代码复用率。正式升级报告需锁定双方提交、未提交差异和比较范围 |
| [规模实测](reports/Scale.md) 已记录开放接收者共享、延迟绑定和统一索引。固定布局 5,000 类型的 E2 Player 从空环境到首读的托管增量中位数由 5,580 KiB 降至 96 KiB | 该数据只适用于报告中的样本，不能推算 UPM 或其他平台收益。继续使用共享 C# 生成器，当前无实测依据新增整套 C++ 生成链 |
| [生成器](runtime/Editor/SignatureGenerator.cs) 输出 `partial SignatureCalls`，现有委托、自动注册、打包等生成文件还会续写若干 Runtime 类型。[构建处理](runtime/Editor/PlayerBindings.cs) 要求生成目录位于 Assets 并校验编译标识 | 拆包的首要技术工作是移除跨程序集 partial 依赖，保留包内部合法的 partial。原有成功报告不代表独立 asmdef 已验收 |

## 3. 最终交付布局

开发仓库继续保留上游快照、适配、补丁、工具、测试和报告。只把已组装的运行时、Editor 工具、模板、资源、适用插件、导入元数据和许可证放入可发布包。建议发布目录为 `dist/com.xzlua.runtime/`，包名暂定，可在首版发布前统一调整。上游裸源码树和已组装源码不能同时进入 Unity 编译。

### 用户提出的本地方案

~~~text
MyGame/
├── Assets/
│   ├── Scripts/                  原有 C# 业务及 asmdef
│   ├── LuaScripts/               原有 Lua 业务
│   ├── XLuaConfig/               项目自己的导出配置
│   └── XZLuaGenerated/           项目生成产物，含 link.xml
├── XZLua/                        与 Assets 同级的包根目录
│   ├── package.json
│   ├── Runtime/
│   │   ├── XZLua.Runtime.asmdef
│   │   ├── Resources/
│   │   └── Plugins/
│   ├── Editor/
│   │   ├── XZLua.Editor.asmdef
│   │   └── Templates/
│   ├── LICENSE
│   └── Third Party Notices.md
├── Packages/
│   ├── manifest.json
│   └── packages-lock.json
└── ProjectSettings/
~~~

在已有 `Packages/manifest.json` 的 `dependencies` 对象中合并下面的依赖，保留项目其余条目。路径相对 `Packages/` 解析。`XZLua/package.json` 中的 name 与依赖键一致。参见 [Unity 2022.3 本地包路径](https://docs.unity3d.com/2022.3/Documentation/Manual/upm-localpath.html)。

~~~json
{
  "dependencies": {
    "com.xzlua.runtime": "file:../XZLua"
  }
}
~~~

- 本地开发验证上述一种安装方式。后续用同一份已核验内容试装固定版本的 tarball、Git 或内部 Registry 包，至少验证一种不可写安装。保留 `.meta` 与 GUID，验证插件导入设置和资源查找。修改本地目录不能代替发布锁定，记录包内容摘要。
- 选择一个来源。项目已有旧 xLua、旧 XZLua、手工修改的 Wrap 或同名 `xlua.dll` 时先列出冲突、备份并规划迁移，禁止自动删除未知文件。包提供完整 XLua API，业务工程无需另装原版 xLua。
- 自动生成仍写到项目 Assets 下。新项目候选目录为 `Assets/XZLuaGenerated/`，兼容已有合法 GenPath。旧工程中发生路径变更时校验所有权和内容哈希，避免重复生成。不要向只读包、Library/PackageCache 或上游源码回写。项目配置、绑定结果、插件选择属于不同数据，分别管理。

## 4. P0 · 先打通程序集与注册协议

[Unity 的 Package 程序集规则](https://docs.unity3d.com/2022.3/Documentation/Manual/cus-asmdef.html)要求包内脚本归属程序集定义。[Unity 程序集引用规则](https://docs.unity3d.com/2022.3/Documentation/Manual/ScriptCompilationAssemblyDefinitionFiles.html)规定 asmdef 程序集不能反向引用默认 Assembly-CSharp。C# 的 [partial 类型规则](https://learn.microsoft.com/en-us/dotnet/csharp/programming-guide/classes-and-structs/partial-classes-and-methods)要求同一类型各部分在同一程序集、同一模块内。单纯移动文件或增加 using 不能解决这些问题。

~~~text
引用方向（箭头指向被引用方）

XZLua.Editor ─────────────────────► XZLua.Runtime
游戏业务程序集 ──────────────────► XZLua.Runtime
项目生成绑定 ────────────────────► XZLua.Runtime
项目生成绑定 ────────────────────► 所需游戏类型

运行时由项目生成入口向 Runtime 注册只读描述与工厂。
Runtime 无需编译时引用游戏程序集或生成程序集。
~~~

1. **先验证最小闭环。** 分离 Runtime 与仅 Editor 的 asmdef，保留 `XLua` 命名空间。用一个业务类型、一个字段、一个重载、一种委托、一种 GCOptimize 结构体验证首次 Play、第二次 Play、干净 IL2CPP 构建和真实 Player。先分别覆盖默认程序集与独立业务 asmdef。运行时禁止依赖 UnityEditor。
2. **按项目类型选择生成落点。** 普通项目可把生成文件归入 Assembly-CSharp，使其可直接访问默认程序集里的业务类型。纯 asmdef 项目可使用显式引用 Runtime 和业务程序集的生成程序集，或按业务程序集放置注册代码。混合项目、非公开类型、代码裁剪和多程序集同名类型单独验证。不得要求 Runtime 反向引用游戏，也不能让一个自定义 asmdef 去引用 Assembly-CSharp。
3. **逐个替换跨程序集 partial。** 盘点 `XZSignatures.g.cs`、`XLuaGenAutoRegister.cs`、`DelegatesGensBridge.cs`、`WrapPusher.cs`、`PackUnpack.cs` 和其他模板。覆盖 `SignatureCalls`、`ObjectTranslator`、`InternalGlobals`、`DelegateBridge`、`StaticLuaCallbacks`、`CopyByValue` 等连接点。优先复用已有注册入口，缺少时建立尽量小的公开注册协议，保持内部类型封装。委托桥、结构体读写与回调保留 AOT 所需的强类型入口。
4. **保证注册时序与所有权。** 用版本和内容标识识别生成代码，确保首次业务 `LuaEnv` 使用前已可用。处理 Editor 非 Play 使用、首次编译、禁用 Domain Reload、重进 Play、同一进程多个环境及关闭重建。重复注册要幂等，过期标识和不兼容协议需明确报错。全局仅保存不可变描述和无环境引用的工厂，环境相关闭包与 Lua 引用禁止泄漏到静态注册表。
5. **衔接原有自动构建。** 将依赖 `Gen_Flag`、旧程序集位置和默认目录的检查迁移到实际注册模块和构建标识。保留空缓存生成、增量更新、删除改名恢复、内容冲突保护、Player 裁剪前检查及构建失败提示。模板和资源通过包内稳定路径定位，验证旧版代码中的硬编码 `Assets/XLua` 与同名资源。
6. **分阶段交付运行模式。** 先让四种配置从同一包源码分别生成可独立安装的候选包，每次只启用一套 Win64 插件。再评估一个包内切换 D、D+、E1、E2 的可行性。验证同名 DLL 导入冲突、Editor 重启、平台筛选、编译宏一致性、构建后唯一插件及指纹。无法可靠隔离时保留互斥版本，不能要求将多个同名 DLL 同时加载。运行模式设置界面是后续可选项。

## 5. P0 · 让上游升级可以重复执行

### 来源和责任边界

| 来源 | 尽量原样复用 | 适配时守住的边界 |
|---|---|---|
| 腾讯 xLua | 对外 API、环境、对象身份、注册与委托基础、官方互调测试 | 基于锁定子集组装，记录每处修改的目的和上游前后行为。继承已有接口时区分默认规则与已登记兼容差异 |
| 原版 ZLua | 对可独立编译的输出工具、布局归一化及分配器逐个评估 | 参考 `53c47d0` 的方法描述复用、索引、内存池和通用回退。与其 IL2CPP 私有布局强耦合的代码先核对 ABI 和依赖，重载、数值、事件、生命周期不可并存两套裁决 |
| ZXLua 的 ZLuaVM | 解释器、字节码、内联缓存与 JIT 已有源码 | 单独记录来源提交、工作区覆盖和本地修改。与原版 ZLua 分开锁定。VM 只消费经验证的执行与失效条件 |
| 标准 Lua 与原生插件 | 锁定标准 Lua 源码、导入设置和构建参数 | 记录 Lua ABI、平台、Unity、编译宏、源文件和 DLL 指纹。修改原生代码后必须重建相关产物 |
| XZLua | 现有注册、绑定、转换、引用管理及验证工具 | 同一项规则只保留一个权威定义。优先改造现有代码，无须先进行大规模目录迁移 |

### 升级流程

1. **建立输入清单。** 复用 [上游版本校验](tools/upstream.py)、[原生构建](tools/native.py) 及 [ZXLua 历史快照](tools/freeze.py)。每项来源记录 URL、版本、完整提交号、选取文件、摘要、许可证与本地变更。标明直接引入、改造复用或仅参考设计。保留未经 XZLua 修改的独立对照。官方兼容用例、性能基线和候选版本分别标识。
2. **收紧修改范围。** 给补丁登记影响文件、适用版本与模式、必要性、负责的规则、覆盖测试及移除条件。优先处理反复修改的 ObjectTranslator、MethodWarpsCache、Utils、Generator。能在同一程序集使用扩展入口时就避免大段替换上游方法。跨程序集采用注册接口。补丁数量下降不能替代行为验证。
3. **隔离更新候选。** 后续可在 `tools/upstream.py` 上扩展或新增薄命令入口。当前校验锁定版本，附录的 `sync.py` 只是接口示意。对比原版本、上游新版本、本地适配三方差异。在 `test/` 新目录导出并重放补丁，检查适用条件、声明、模板、插件与编译宏。遇到冲突或缺失输入时保留差异报告，原工作树、锁文件和已发布包不动。
4. **核对语义变化。** 用相同输入比较旧上游、新上游、旧 XZLua 和新候选。区分上游本身的改变、主动选择的兼容差异和未解释的新回归。不得通过刷新预期值掩盖差异。确认修复已被上游吸收后，移除重复补丁并保留复现用例。
5. **构建与回滚。** 同一份已组装源码可暂时导出传统 Assets 树和 UPM 目录，业务工程只安装其一。校验两种交付的规则、生成标识和差分结果。记录可复现的包版本、内容摘要及项目配置。试装旧版、升级到候选、降回旧版，分别清理或重建有归属标记的生成物。回滚时包、插件、协议、项目依赖和生成代码要成套匹配。
6. **跟踪维护成本。** 每次升级列出上游修改文件数、人工冲突点、可删除补丁、仍需单独适配的规则、重新执行的用例和耗时。以升级所需人工工作和风险为评价依据。

## 6. 主线实施与验收清单

| 批次 | 要交付的结果 | 失败时如何处理 |
|---|---|---|
| A · 固定现状 | 记录源码和包指纹，复跑代表性对照，列出全部跨程序集 partial、内部访问、模板路径及插件依赖 | 保留旧发布和工作区改动，标明未能复现的条件 |
| B · 先跑通 UPM | 建议先用 D 验证托管程序集，再用 E2 穿透原生路径。验证同级本地包与只读安装，默认、独立与混合 asmdef | 修复统一生成与注册入口。不得将包内源码临时复制回 Assets 来宣称 UPM 通过 |
| C · 迁移与升级 | 干净安装、已有 xLua 项目迁移、无需改动代表性业务代码、重复打开、改名删除、配置变化、升级和降级 | 保留手工代码，冲突明确指向文件和原因。单列需调整的 asmdef、内部 API 或业务定制 |
| D · 全矩阵 | 四个模式双端差分、官方互调、热路径计数、60 项速度与 GC、规模和生命周期回归。验证 Win64 IL2CPP 的 Minimal 与 High 裁剪 | 不降低原有标准。标明仅已覆盖的平台与未验证的构建配置，定位装包引起的变化 |
| E · 上游演练 | 锁定版本可重建，另选待评估的上游版本做隔离升级。保存差异和回滚演练结果。无合适目标版本时仅标注已完成重建 | 不能将补丁应用成功等同于兼容。未经解释的差异禁止替换已验证基线 |

**可复用的验证入口** 包括 [自动生成](tools/autobuild.py)、[互调](tools/interop.py)、[双端差分](tools/parity.py)、[速度](tools/bench60.py)、[GC](tools/gc60.py) 和 [规模](tools/scale.py)。现有脚本有的按 Assets 目录解包，接入新安装方式后应共用同一批业务夹具与判定规则。区分旧报告、候选实测和未执行项，不能用 Assets 安装结果替代 Package 集成验收。

**工作区要求。** 主线操作 `D:\workspace\xzlua`，原 `D:\workspace\zxlua` 只读参考。所有测试工程、临时文件、日志、原始结果和构建缓存都使用 `xzlua\test\` 下本批专属子目录，设置 TMP、TEMP、TMPDIR。保留在途修改。打包只包含交付内容，避免将上游仓库、测试工程、原始结果和本地路径带入业务包。

## 7. 可直接转给 main 的任务

> 请读取 `D:\workspace\xzlua\HANDOFF-upstream-upm.md`，结合前两份 handoff 和最新规模验收继续实施。四个目标是双端语义统一、高性能低 GC、超大型项目规模可控、上游源码可持续同步。优先打通与 Assets 同级的本地 UPM 包、跨程序集注册与自动生成，再完成上游隔离升级、回滚和原有测试矩阵。保持原有 xLua 业务 API，复用现有工作。每批给出实际产物、测试证据和未验证范围。

---

## 附录 A · 关于上游更新与复用 ZLua 的对话

以下为本次交接涉及的两轮用户原话及助手答复。保留当时的目录示例、架构图和取舍，调整 Markdown 标题层级与代码围栏，省略查询过程。对话中的目录、命令、类和 UI 是讨论方案。主线按前文的实测基线和分阶段验收执行。

### 用户

> 话说这个xlua 会不定时的更新，如何最大的化用zlua的源码呢？

### 助手

我的建议是，**把 XZLua 设计成一个能够长期跟随 xLua 和 ZLua 上游演进的增强层，尽可能直接复用上游源码，减少自己维护的代码。**

我刚检查了当前工程，发现已经有不错的基础，但还可以进一步收紧。

#### 一、目前的源码复用情况

| 来源 | 当前 XZLua 的做法 |
|---|---|
| 腾讯 xLua | 保留原版源码，通过补丁集成 |
| Lua 5.3.5 | 保留原版源码和版本校验 |
| 原版 ZLua | 借鉴部分绑定设计和实现 |
| ZXLua 的 ZLuaVM | 直接复用大量 C++ 源码 |
| XZLua 自身 | 负责统一绑定、转换和原生加速 |

我实际对比了当前工作区。

| 检查项 | 数量 |
|---|---:|
| xLua 补丁 | 7 个 |
| 涉及上游文件 | 17 个 |
| 被多个补丁重复修改的文件 | 7 个 |
| ZLuaVM 对比源码文件 | 68 个 |
| 忽略换行差异后完全一致 | 50 个 |
| 存在差异 | 18 个 |

这里的 ZLuaVM 来自我们之前的 **ZXLua**，需要和原版 ZLua 区分开。

#### 二、我认为最理想的工程结构

~~~text
XZLua/
│
├── vendor/                    上游原始源码
│   ├── xlua/
│   ├── zlua/
│   ├── zluavm/
│   └── lua/
│
├── adapters/                 最小化上游适配
│   ├── xlua/
│   ├── zlua/
│   └── zluavm/
│
├── core/                     XZLua 自有核心
│   ├── TypeSystem/
│   ├── Binding/
│   ├── Conversion/
│   ├── Execution/
│   └── Lifetime/
│
├── backends/
│   ├── Mono/
│   └── IL2CPP/
│
├── patches/                  无法通过扩展完成的修改
├── tools/                    上游同步与构建
└── test/                     自动兼容性验证
~~~

上游原始源码保持完整，版本独立锁定。我们尽可能将自己的逻辑放在上游源码之外。

#### 三、哪些 ZLua 源码值得最大化复用？

我会分成三类。

##### 第一类：尽可能直接复用

这类代码与业务语义耦合较低，适合保留上游实现。

| 模块 | 复用方式 |
|---|---|
| ZLuaVM 解释器 | 直接复用已有 ZXLua 源码 |
| Native JIT 编译器 | 直接复用 |
| 字节码执行 | 直接复用 |
| 内联缓存基础设施 | 复用并保留适配接口 |
| C++ 代码输出工具 | 按依赖情况直接引入 |
| 内存池基础设施 | 审查生命周期后提取复用 |

##### 第二类：适配后复用

| 原版 ZLua 模块 | 可复用能力 |
|---|---|
| `MethodBridgeCodegen` | 签名合并、C++ 桥接生成 |
| `PropertyBridgdeCodegen` | 属性执行器生成 |
| `MetaBinding` | 方法元数据共享 |
| `ByValPayloadPool` | 结构体分级内存池 |
| `FastMetatable` | 快速成员访问 |
| `MethodOverloadResolver` | 候选分组与索引技术 |
| `BridgeIdentity` | 稳定的桥接标识 |

这些模块需要先拆清上游依赖，确保能够消费 XZLua 的统一规则。

##### 第三类：坚持由 XZLua 统一维护

这部分即使原版 ZLua 有现成实现，我也不建议直接并入第二套完整逻辑。

- 数值转换规则
- 重载决策规则
- nil 与可空类型规则
- 引用所有权
- 委托身份和事件生命周期
- 异常传播
- xLua 兼容性

这些正是之前 ZXLua 出现大量 Bug 的高风险区域。

#### 四、进一步减少对 xLua 的侵入

目前 XZLua 已经使用补丁机制，但有些文件被多个补丁反复修改。

例如：

| xLua 文件 | 涉及补丁次数 |
|---|---:|
| `ObjectTranslator.cs` | 5 |
| `MethodWarpsCache.cs` | 4 |
| `Utils.cs` | 4 |
| `Generator.cs` | 3 |
| `LuaEnv.cs` | 3 |
| `LuaTable.cs` | 3 |

上游一旦修改这些文件，升级冲突就容易集中出现。

我希望进一步演进为：

~~~text
原版 xLua
    │
    ├── 少量稳定扩展入口
    │       │
    │       └── XZLua 独立实现
    │
    └── 原版默认行为
~~~

优先使用以下方法。

1. `partial class` 扩展。
2. 编译期生成的扩展入口。
3. 独立的静态辅助组件。
4. 最小化的源码补丁。

热路径需要避免为了扩展性增加额外的虚调用、委托分配和装箱。

#### 五、建立自动化上游升级机制

这是我认为长期最有价值的事情。

未来 xLua 或 ZLua 发布新版本，我们应该能执行类似以下的命令。这是建议设计的接口，目前尚未实现。

~~~powershell
python tools/sync.py xlua --version <新版本>
python tools/sync.py zlua --version <新版本>
~~~

自动执行整个过程。

~~~text
获取指定上游版本
        ↓
生成源码差异报告
        ↓
检查扩展入口是否变化
        ↓
验证补丁是否适用
        ↓
构建未经修改的上游对照版本
        ↓
构建 XZLua 候选版本
        ↓
官方兼容测试
        ↓
Mono / IL2CPP 差分测试
        ↓
GC 与万级类型测试
        ↓
60 项性能回归
        ↓
输出升级评估报告
~~~

即使补丁全部成功应用，也必须验证行为。上游可能改变了某个功能的实现语义，而代码仍然能够正常编译。

#### 六、最终我希望达到的效果

~~~text
       腾讯 xLua 持续更新
                │
          API 与兼容能力
                │
                ▼
原版 ZLua ──→ XZLua 统一核心 ←── ZLuaVM
原生优化       │               VM / JIT
               │
        ┌──────┴──────┐
      Editor        IL2CPP
~~~

各个项目的技术成果能够独立更新，XZLua 只维护必要的连接和统一规则。

**我甚至建议将“上游可升级性”设为 XZLua 的第四个核心架构目标。**

1. 双端语义统一。
2. 高性能、低 GC。
3. 超大型项目规模可控。
4. 上游源码可持续同步。

最大化复用的衡量标准应该包括每次上游更新需要人工修改多少地方、维护多少独立规则，以及需要承担多少回归风险。单纯追求复用源码的行数，反而可能把原版 ZLua 的双运行时维护成本一起引入。

## 附录 B · 关于 Unity Package 与原业务代码的对话

### 用户

> 话说你这个plan ，最终放在unity 工程里面，是不是直接放在 Assets 同级目录，不放在Assets 里面把，是不是组合成一个package ，然后走原来的代码，引用这个packge

### 助手

对，我非常赞成这个方向。**最终应该将 XZLua 交付为一个独立的 Unity Package，通过 UPM 引用，业务工程继续使用原来的 xLua API。**

而且我建议把开发工程和最终交付的 Package 分开。

#### 一、最终 Unity 工程目录

~~~text
MyGame/
├── Assets/
│   ├── Scripts/
│   ├── LuaScripts/
│   ├── XLuaConfig/
│   └── XZLuaGenerated/       自动生成的业务绑定
│
├── Packages/
│   ├── manifest.json
│   └── packages-lock.json
│
├── XZLua/                    独立 Package
│   ├── package.json
│   ├── Runtime/
│   ├── Editor/
│   ├── Plugins/
│   ├── Resources/
│   ├── Templates/
│   └── LICENSE
│
└── ProjectSettings/
~~~

`XZLua` 与 `Assets` 同级。

在 `Packages/manifest.json` 中添加：

~~~json
{
  "dependencies": {
    "com.xzlua.runtime": "file:../XZLua"
  }
}
~~~

Unity 官方支持这种本地 Package 引用方式。[Unity 2022.3 官方文档](https://docs.unity3d.com/2022.3/Documentation/Manual/upm-localpath.html)

以后也可以通过 Git 地址或内部 Package Registry 安装。

#### 二、业务代码保持原样

以前的 C# 代码：

~~~csharp
using XLua;

public class Game
{
    LuaEnv luaEnv = new LuaEnv();

    public void Start()
    {
        luaEnv.DoString("print('Hello')");
    }
}
~~~

以前的 Lua 代码：

~~~lua
local GameObject = CS.UnityEngine.GameObject
local player = GameObject("Player")
~~~

目标是全部保持不变。

| 内容 | 是否需要修改 |
|---|---|
| `using XLua` | 无须修改 |
| LuaEnv | 无须修改 |
| LuaTable | 无须修改 |
| LuaFunction | 无须修改 |
| `CS.xxx` | 无须修改 |
| LuaCallCSharp | 保留 |
| CSharpCallLua | 保留 |
| GCOptimize | 保留 |
| 原版 xLua 源码和插件 | 由 Package 替换 |
| 自定义 asmdef | 可能需要增加程序集引用 |

这是最终兼容目标，仍需要通过真实业务工程验证。原版 xLua 和 XZLua 不能重复安装，否则会出现类型及插件冲突。

#### 三、这里有一个必须提前解决的架构问题

我刚检查了当前生成代码，发现我们现在使用了大量 `partial class`。

包括：

- `SignatureCalls`
- `ObjectTranslator`
- `DelegateBridge`
- `StaticLuaCallbacks`
- `CopyByValue`
- `InternalGlobals`

C# 要求同一个 partial 类型的各部分必须位于同一个程序集。[微软 C# 文档](https://learn.microsoft.com/en-us/dotnet/csharp/programming-guide/classes-and-structs/partial-classes-and-methods)

如果直接将 Runtime 放入独立 Package 程序集，业务生成代码仍放在 Assets 中，就会出现跨程序集问题。

所以目前还不能简单地把目录搬过去。

##### 我建议改成注册式生成架构

~~~text
       XZLua Package
   ┌──────────────────────┐
   │ XLua API             │
   │ 统一绑定核心          │
   │ 注册接口              │
   │ Mono / IL2CPP        │
   │ Native Plugins       │
   └──────────▲───────────┘
              │ 注册
              │
   ┌──────────┴───────────┐
   │ 自动生成的业务绑定    │
   │ XZLuaGenerated       │
   └──────────┬───────────┘
              │
         游戏业务类型
~~~

生成代码通过明确的注册入口接入 Package。

这样可以保证：

- Package 不需要引用游戏业务程序集。
- Package 可以保持只读。
- 游戏新增类型无需修改 Package 源码。
- 每个游戏拥有独立的绑定结果。
- Editor 和 IL2CPP 继续共享生成规则。
- 注册发生在初始化阶段，热路径可以继续使用直接调用。

#### 四、开发仓库和交付 Package 分离

我们自己的开发仓库可以是：

~~~text
D:\workspace\xzlua\
├── vendor/
│   ├── xlua/
│   ├── zlua/
│   └── lua/
├── native/
├── runtime/
├── patches/
├── tools/
├── test/
├── reports/
└── dist/
    └── com.xzlua.runtime/    最终交付包
~~~

业务项目只需要引用最终交付包，不需要携带上游源码仓库、补丁工具、benchmark、测试工程和历史报告。

#### 五、理想情况下还可以统一四个版本的交付

~~~text
com.xzlua.runtime/
├── Runtime/
├── Editor/
├── Plugins/
│   ├── Standard/
│   ├── Bridge/
│   ├── AOT/
│   └── JIT/
└── package.json
~~~

在 Unity 的 Project Settings 中选择运行模式。

~~~text
XZLua Settings

Runtime Engine
    ○ Standard
    ○ Bridge
    ○ ZLuaVM AOT
    ● ZLuaVM JIT

Automatic Binding     ✓
Runtime Diagnostics   □
~~~

同一个 Package 管理多个模式，构建时只包含选中的原生插件。这里需要解决同名 DLL 的导入隔离及 Editor 切换时的重新加载问题。

**我建议把 UPM Package 化提升到 P0 架构任务。**

甚至应该在大规模调整绑定生成器之前，就确定好程序集边界和注册协议。否则我们刚完成生成器重构，将来为了 Package 化可能又要重构一次。

最终希望用户接入 XZLua 只需要三步：

1. 移除旧 xLua 框架及生成产物。
2. 安装 XZLua Package。
3. 直接进入 Play Mode，自动生成绑定。

之后升级整个 Lua 框架，只需要更新 Package 版本。

## 附录 C · 本次交接请求

**用户**

> 我们上面讨论的 [Image #1] 4个核心+ unity package的 讨论 的对话内容+ plan 你写到md里面

截图中的四项原文见本文第 1 节和附录 A 的结尾。附录只用于说明决策背景，实际迁移前须保留手工改动并验证程序集、生成代码和插件的兼容性。
