# 腾讯 xLua 互调兼容性验收

2026-12-15 · Windows x64 · Unity 2022.3.62f2 · [官方测试结果](interop.json) · [60 项速度倍数](Bench60-speed.csv) · [交互对照](Bench60.html)

## 结论

四种安装包均通过腾讯 xLua v2.1.16 的 [Test/UnitTest](https://github.com/Tencent/xLua/tree/v2.1.16/Test/UnitTest) 默认启用的 273 项。每个版本各运行四次，涵盖 Unity Editor Mono 和 Win64 IL2CPP Release Minimal 的协程与主线程。两轮的用例集合相同，不能把四轮相加当作独立用例数。

| 实现 | Editor 协程 | Editor 主线程 | Player 协程 | Player 主线程 | 对腾讯 xLua 的综合速度 | 胜 / 平 / 负 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A 腾讯 xLua | 273 | 273 | 273 | 273 | 1.00× | 基准 |
| D 原版 DLL | 273 | 273 | 273 | 273 | 0.87× | 18 / 0 / 42 |
| D+ 标准桥接 | 273 | 273 | 273 | 273 | 2.51× | 60 / 0 / 0 |
| E1 AOT | 273 | 273 | 273 | 273 | 5.66× | 60 / 0 / 0 |
| E2 JIT | 273 | 273 | 273 | 273 | 15.70× | 60 / 0 / 0 |

每轮覆盖 Lua 调 C# 普通组 106 项、反射组 80 项和 C# 调 Lua 87 项。四个候选版本合计执行 4,368 次，失败 0 次。原版对照额外执行 1,092 次。

## 复现与修复

旧包遇到 FirstPushEnum 和 LuaTestType 时，把枚举内部的 value__ 生成为 C# 字段访问代码，触发 CS1061。仅在临时工程排除该字段后，旧包每轮通过 257 项。现在由[签名生成器](../runtime/Editor/SignatureGenerator.cs)统一排除标记为 SpecialName 的字段，原包解压后直接生成和编译。

下表中的每个用例都来自普通组和反射组。合计 16 项，修复集中在[绑定层](../runtime/Binding.cs)，没有给不同 VM 增加选择逻辑。

| 原失败用例 | 项数 | 修复与边界 |
| --- | ---: | --- |
| CaseCalc1 | 2 | Lua 可重复传入一元运算的操作数。仅在两槽原始值相等时去掉重复槽。 |
| CaseNewClass7、CaseVisitStaticMemFunc_3 | 4 | 正常匹配失败后，用原始相等检查注册类表，识别静态方法冒号写法。普通表或伪造 UnderlyingSystemType 字段不会通过。 |
| CaseOutRef1、CaseOutRef2、CaseOutRef3 | 6 | 先匹配实际输入，允许固定签名末尾保留纯 out 对应的占位。ref 仍需有效输入。有正常重载时优先选择正常重载。 |
| CaseVariableParamFunc3、CaseVariableParamFuncNoParam | 4 | 数值与字符串的 params 元素允许复用 xLua 转换器。重载按首元素检查类型，转换只在选中后发生。普通参数继续逐项校验。 |

兼容行为会影响错误输入。例如单候选 params int[] 收到不可解析的字符串时，xLua 的整数读取器可能得到 0。需要原先严格检查的业务可以按 LuaEnv 设置 `env.StrictParams = true`。该设置对已缓存的方法同样生效。[回归测试](../validation/Verify.cs)检查了两种设置、同一调用点反复切换输入、错误接收者、占位数量和重载优先级。未放开任意额外参数、任意类型转换或省略 ref 输入。

## 证据和范围

- [验收命令](../tools/interop.py)按固定 Git 提交读取测试源文件，只给 LuaTestCommon.cs 增加 Win64 结果目录分支。用[无界面入口](../tools/UpstreamTests.cs)运行上游 main.lua，保持 Lua 测试和断言不变。未启用上游注释的 GenCode、LuaTdr 测试。
- 分开核对协程与主线程的完整用例名、成功日志、失败文件及入口返回值。每个候选记录对应安装包、插件及 Player 程序集的 SHA-256。离线测试用同一插件摘要连接[安装包验收](validation.json)和[性能原始记录](bench.json)。
- [高裁剪记录](high.json)覆盖 4 个 Release、4 个 Development Player 的分配采样，以及 E1 和 E2 关闭内联向量的 2 个别名测试。这里运行项目自己的回归夹具，官方 273 项使用 Minimal 裁剪。
- [完整性能结果](Bench60.md)按 8 轮的耗时中位数逐项比较，综合速度取等权几何平均。D+、E1、E2 的每一项在 8 轮中都比腾讯 xLua 快。与同模式 ZXLua 相比，E1 的 #5、#25、#60 分别慢约 9.3%、5.5%、6.0%，属于告警。三个主力版本均通过同模式预算。要求所有版本对所有基准逐项获胜的更严格检查未通过，原插件对照 D 也未通过同模式预算。
- 本次验收支持进入 Win64 业务试迁移。尚未验证实际业务依赖、Android ARM64、iOS、长时间换域、Hotfix 或 HybridCLR，未替换现有生产工程。
