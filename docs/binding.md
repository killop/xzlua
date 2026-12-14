# XZLua 的绑定和执行

### Win64 版本

[打包脚本](../tools/package.py)在固定上游的临时副本中依次应用[事件转换](../patches/001-event-caster.patch)、[签名计划](../patches/002-signature-plans.patch)和[转换与表访问](../patches/003-shared-codecs.patch)。E1 和 E2 接着应用 [VM 适配](../patches/004-native-layout.patch)。三种构建最后都应用[按需绑定](../patches/005-demand-binding.patch)，共用以下托管入口。

1. 上游负责发现成员和维持对象身份。方法、属性访问器、构造器和[非字符串索引器](../runtime/Indexer.cs)通过 `_GenMethodWrap` 建立候选。在[首次选择](../runtime/Binding.cs)时为整组候选准备输入、输出和参数方向，执行前通过 `Select` 和 `Match` 一次确定实际成员。数值优先级只适用于 `int`、`float`、`double`，同分保留候选顺序。索引器在返回值前补入 xLua 元表所需的成功标志。
2. [生成器](../runtime/Editor/SignatureGenerator.cs)按开放签名生成 AOT 注册。普通签名用[开放委托](../runtime/SignatureCalls.cs)，纯 out 的专用双返回与 ref 分离。没有匹配的执行器时由原版反射调用已选成员，重入时另取参数数组，返回前清空引用。调用已开始后不重试。
3. [读写器](../runtime/Accessors.cs)优先使用同一 ObjectTranslator 的类型化转换。基础类型委托按泛型实参缓存，decimal 和自定义读写器仍留在当前环境。表键与路径的读取共享空值检查，常规读取、写入及路径访问在异常时均通过 TableFrame 恢复栈顶。VM 命中的表操作直接访问注册表，不改变栈顶。字段、三参构造和事件需要生成成员访问表达式。未生成逐类型 Wrap，但新增成员仍可能改变生成文件。[事件访问器](../runtime/EventPlan.cs)仅在访问器成功后更新当前环境的[弱订阅记录](../runtime/LuaEventSubscriptions.cs)。
4. E1、E2 额外应用[宿主适配补丁](../patches/004-native-layout.patch)。[布局计划](../native/Layout.cs)提供当前环境允许使用的对象、字段、索引器、向量和成员。两种 VM 模式复用[同一原生适配](../native/layout.cpp)和[同一调用边界](../native/host.cpp)。
5. [调用断言](../validation/Verify.cs)覆盖同一调用点替换函数、异常后的调用次数、重入、索引器、参数方向和退订。[运行证据](../reports/validation.json)区分强类型、反射、缓存及机器码命中。完整业务兼容、其他 ABI 和长时间换域仍需单独验收。

## 方法组首次使用

`_GenMethodWrap` 在注册时固定候选清单和顺序，读取方法名只得到闭包。`MethodWrap.Select` 第一次检查参数前才让原 `MethodWrapsCache` 初始化该组的转换器和开放委托。准备成功后解除对缓存的引用。准备失败会保留待初始化状态，同组递归准备会抛出异常。业务方法执行中的递归仍走原调用流程。手工传入已初始化候选的公开构造器不重复初始化。

E1 和 E2 注册时把 xLua 的函数槽号保存在原闭包上。准备完成后才根据签名启用标量回调或观察首次实际调用，直接方法入口仍要求执行成功。固定回调的指针由同一环境复用。

`XZLUA_TRACE` 下的 `XZDEMAND` 验证从 Lua 取方法、首次调用、重复调用并切换重载后的准备总数增量依次为 0、1、1。报告的 `demand` 数组后三项分别为首次耗时、随后 1,000 次的总耗时和每秒时钟计数。验证还检查参数个数错误后仍能调用。记录时间包含 C# 到 Lua 再回到 C# 的往返。

## 从注册到失效

| 阶段 | 规则归属 | 失配时的行为 |
| --- | --- | --- |
| 生成 | 签名生成器过滤不支持的字段修饰符。只有已注册且可访问的字段和经验证的编译器自动属性进入布局 | 保留原来的访问器，包含自定义 getter、setter 和只读约束 |
| 声明 | 仅 Unity 2022.3 Win64 IL2CPP 的已知 ABI 可按元数据取得字段偏移、数组头和方法入口。列表还核对 `_items`、`_size` 和 `_version` | 缺失元数据时不提交相应计划。数组下标和列表容量每次读取时重新检查 |
| 对象 | [对象头](../native/object.h)保留 xLua 对象池索引、环境内的计划和临时借用的对象地址。仅依赖当前非移动 GC，GCHandle 在取得地址后立即释放 | 替换、显式 release 和终结先使借用失效。xLua 对象池继续拥有对象 |
| 成员 | 首次成功调用后只发布被选中的 MethodBase。重载组只学习精确 Int32 胜者，其他标签或溢出仍经原绑定器 | 修改元表或方法、读写器表撤销相关缓存。替换静态表中的函数会改变版本，编译后的循环须重新检查 |
| 执行 | 解释器和 JIT 在调用前检查闭包、类型和参数。进入业务代码后的异常只传播一次 | 不重新调用已执行的业务。委托和 LuaFunction 的返回值失配时按原转换器处理栈上的结果 |
| 字符串 | 表访问保留一个最近使用的短键。字段读取与参数转换分方向缓存，每个环境每个方向至多 64 个 CLR 字符串。参数只复用短 ASCII 且不含零字节的字符串。Lua 收集前清理弱键，CLR 句柄在冲突替换和关域时释放 | 其他编码和长字符串交给 xLua，字段写入始终经过托管写屏障 |

[反向调用](../native/VMCalls.cs)将双整数、向量、短字符串和接口的受支持签名接入 VM 的保护调用。三浮点向量可直接使用调用方的输入和输出缓冲区。未命中编译入口时由同一个保护调用将参数入栈并读取返回值。表读写按键和值的类型组合选择访问器，仅在短字符串键已存在、值类型匹配时直接完成。对外返回泛型值的 Get 保留普通调用边界，避免强制内联后委托在关域检查时仍存活。接口每次都重新取当前函数，继承成员和元方法仍按 xLua 处理。

[验证夹具](../validation/Verify.cs)分别检查字段回写、List 枚举器版本、扩容、越界、协程、释放后的再次访问、向量复制、函数替换和异常后栈顶。报告中 fieldPlans、indexPlans、constructorPlans 和 methodPlans 是创建缓存条目的次数，vectorWrites 统计经过适配器的显式写入。它们不能当成热路径总命中次数。compiledCalls 则统计编译代码进入跨语言调用边界的次数。

## 绑定计划与调用栈

生成器先筛选可访问的签名。首次调用仍走原来的重载选择和参数转换。成功后发布的计划分两类。

- 简单参数和单返回值使用原有 VM 调用缓存。短字符串使用同一 Lua 环境内的驻留键。哈希冲突需重新核对键身份。定义 `XZLUA_FRESH_STRINGS` 可禁用方法的短字符串复用。Dictionary 的读操作调用真实索引器，因此比较器、修改和缺键异常都由 CLR 决定。
- 回调、多返回值、Transform 向量属性和自定义结构体使用[保留 Lua C 调用帧的执行器](../native/host.cpp)。每次进入前检查接收者、参数数量及具体类型。进入后先复制参数，回调返回时重新取得栈顶。只有已证明为普通字段的读取可以直接复制数据。重入和抛错不触发第二次调用。

事件在一次原生调用中核对注册表双向映射和实例接收者的对象池索引，仍由托管层从原对象池取得实例，只复用存活的弱委托。冷调用、已回收的委托及组合处理器回到原转换器。两条路径都调用同一个 `EventPlan.Apply`，在增删访问器成功后更新订阅，不在原生层记录另一份订阅顺序。

## xLua 打包的自定义值类型

[生成补丁](../patches/004-native-layout.patch)让读写器模板与 CopyByValue 使用相同的有序字段清单和打包尺寸。对启用 GCOptimize 且通过签名过滤的 Int32、Single、Double 字段，E1 和 E2 复用 [xLua 现有的原生读函数](../native/xlua/xlua.c)。读取时核对实际内存长度、打包头、元表身份和字段边界。生成的结构体读函数在一次跨语言调用中检查打包头、长度和元表中的类型编号。编号既可由 Lua 整数表示，也可由 xLua 写入的等值浮点数表示。通过后交给原 CopyByValue.UnPack，失败时继续走原类型检查和转换。`packedBuffers` 统计这一读取入口的命中次数。托管布局中的填充字节不参与偏移计算。装箱对象仍由原 getter 处理。字段缓存从实际 getter 的上值生成。元表或其成员表变化后撤销缓存。

对于顺序布局、恰好有三个公开 Single 实例字段的类型，额外核对字段名、打包偏移、装箱偏移、对齐、总尺寸和当前环境的元表。只有全部通过，才允许用同一个 Win64 调用约定执行选定的构造器、二元运算符和实例方法。业务逻辑始终由原成员执行。自定义值保持独立的 xLua 类型和用户数据头，Lua 中赋给另一个局部变量后仍为别名。

Lua 回收时仅在队首处理确认无需释放对象池槽的默认终结器。遇到用户终结器、弱键表、带用户值的对象或者紧急回收时保留常规队列处理。默认终结器判断与实际出队使用相同的打包头检查。

在执行证据中，`textHits` 统计复用短字符串的次数，`frameCalls` 统计已完成的非结构体调用，`recordCalls` 统计打包结构体方法和字段读取。三项计数在 E1/E2 的 Win64 Player 必须大于零，在 Editor 和 D 必须为零。

`packedReads` 记录打包字段原生读函数的调用次数，已填充缓存后直接读取的次数不计入。`packedCollections` 记录无需访问托管池的默认清理次数。验证类型依次存放 int、double 和 float，并定义了自有的加法运算符。测试同时检查第 4 字节的 double、别名写回和自定义终结器。

## P0 与 B1 历史记录

范围为 [固定上游版本](../baselines/xlua.json)和 [P0 业务夹具](../fixture/Actor.cs)。行号对应未打补丁的上游。B1 只改变事件参数转换。下表区分已验证入口与待实施边界。

### 从类型注册到实际调用

| 环节 | 当前实现 | 计划归属 |
| --- | --- | --- |
| 类型注册 | [ObjectTranslator.cs](../vendor/Tencent-xLua/Assets/XLua/Src/ObjectTranslator.cs#L136) 的 getTypeId 触发 TryDelayWrapLoader。先查已加载类型及延迟注册，提前建元表以允许递归加载 | 保留现有环境和类型映射。不得平行创建第二份对象表 |
| 生成或反射 | A 的 XLuaGenAutoRegister 注册 Actor 和 Vector3，生成函数直接检查 Lua 标签并调用业务。B 和 B1 没有这两项注册，委托生成代码设置 Gen_Flag，类型经 Utils.ReflectionWrap 建表 | A 只做对照。D 的委托、接口、泛型及裁剪保留与逐类型注册分开检查。允许动态生成的其他配置也要核对 Emit 分支 |
| 成员发现 | [Utils.cs](../vendor/Tencent-xLua/Assets/XLua/Src/Utils.cs#L402) 的 makeReflectionWrap 分派事件、属性、运算符和方法。第 544 行合并扩展方法。惰性加载另有第 703、785、805 行入口。索引器及字段有专用分支 | 复用上游候选发现。普通、惰性、构造和专用入口最终提供相同的成员描述，保留各自可见性及参数方向 |
| 候选与执行 | [MethodWarpsCache.cs](../vendor/Tencent-xLua/Assets/XLua/Src/MethodWarpsCache.cs#L535) 的 _GenMethodWrap 组织候选。构造器也经第 360 行进入。第 293 行 MethodWrap.Call 有单候选捷径和逐个 Check 两条路径。第 178 行 OverloadMethodWrap.Call 转换并 Invoke | 在 _GenMethodWrap 构造声明信息，在 MethodWrap.Call 的单候选和多候选分支之前统一选择。执行器接收确定的成员、转换步骤和写回目标。不能保留一个能再次选成员的回退执行器 |
| 委托参数 | [ObjectCasters.cs](../vendor/Tencent-xLua/Assets/XLua/Src/ObjectCasters.cs#L418) 的 GetCaster 复用类型匹配的 userdata，仅为 Lua 函数创建桥接。原版 [事件入口](../vendor/Tencent-xLua/Assets/XLua/Src/MethodWarpsCache.cs#L498) 直接创建桥接 | B1 已在创建事件访问器时获取同一个转换器，调用时只转换一次。覆盖 event.single、event.pair、environment.close。订阅和换域管理仍由各自的环境负责 |

### 数值选择的证据与边界

A 的生成代码对两个重载使用相同的两个 LUA_TNUMBER 检查，先命中 int 分支。B 的 [ObjectCheckers](../vendor/Tencent-xLua/Assets/XLua/Src/ObjectCasters.cs#L42) 对 int 和 double 也接受 number，MethodWrap.Call 选第一个通过检查的候选。在本次声明顺序下，两条路径对小数调用均返回整数 0。C 的三个 Player 都返回 double 3.75。

当前保留 [call.numeric 的两组观测](../reports/P0.md)。业务版本与依赖行为未确认，不能把任一侧静默设为所有脚本的默认规则。后续在同一调用点追加整数边界、nil、派生对象和表，再验证缓存失效。只有绑定入口决定候选次序与数值范围，后端没有修改重载优先级的入口。

### 当时列出的后续工作

- 夹具中的 Signatures、IntCalls、DoubleCalls 是业务方法内的观测，能确认成员实际被调用。它们无法确认绑定次数。P1 应分别记录候选选择、缓存命中、执行前回退以及业务进入次数。
- 缓存命中仍需校验影响匹配的值。试匹配不能调用 setter、创建永久引用或执行回调。业务进入后，异常只允许沿当前调用返回。
- B1 不提供通用绑定器。字段、索引器、运算符、构造、扩展方法和惰性成员的统一注册，仍需实现和单独验收。
