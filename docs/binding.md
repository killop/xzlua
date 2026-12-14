# P1 绑定入口记录

范围为 [固定上游版本](../baselines/xlua.json)和 [P0 业务夹具](../fixture/Actor.cs)。行号对应未打补丁的上游。B1 只改变事件参数转换。下表区分已验证入口与待实施边界。

## 从类型注册到实际调用

| 环节 | 当前实现 | 计划归属 |
| --- | --- | --- |
| 类型注册 | [ObjectTranslator.cs](../vendor/Tencent-xLua/Assets/XLua/Src/ObjectTranslator.cs#L136) 的 getTypeId 触发 TryDelayWrapLoader。先查已加载类型及延迟注册，提前建元表以允许递归加载 | 保留现有环境和类型映射。不得平行创建第二份对象表 |
| 生成或反射 | A 的 XLuaGenAutoRegister 注册 Actor 和 Vector3，生成函数直接检查 Lua 标签并调用业务。B 和 B1 没有这两项注册，委托生成代码设置 Gen_Flag，类型经 Utils.ReflectionWrap 建表 | A 只做对照。D 的委托、接口、泛型及裁剪保留与逐类型注册分开检查。允许动态生成的其他配置也要核对 Emit 分支 |
| 成员发现 | [Utils.cs](../vendor/Tencent-xLua/Assets/XLua/Src/Utils.cs#L402) 的 makeReflectionWrap 分派事件、属性、运算符和方法。第 544 行合并扩展方法。惰性加载另有第 703、785、805 行入口。索引器及字段有专用分支 | 复用上游候选发现。普通、惰性、构造和专用入口最终提供相同的成员描述，保留各自可见性及参数方向 |
| 候选与执行 | [MethodWarpsCache.cs](../vendor/Tencent-xLua/Assets/XLua/Src/MethodWarpsCache.cs#L535) 的 _GenMethodWrap 组织候选。构造器也经第 360 行进入。第 293 行 MethodWrap.Call 有单候选捷径和逐个 Check 两条路径。第 178 行 OverloadMethodWrap.Call 转换并 Invoke | 在 _GenMethodWrap 构造声明信息，在 MethodWrap.Call 的单候选和多候选分支之前统一选择。执行器接收确定的成员、转换步骤和写回目标。不能保留一个能再次选成员的回退执行器 |
| 委托参数 | [ObjectCasters.cs](../vendor/Tencent-xLua/Assets/XLua/Src/ObjectCasters.cs#L418) 的 GetCaster 复用类型匹配的 userdata，仅为 Lua 函数创建桥接。原版 [事件入口](../vendor/Tencent-xLua/Assets/XLua/Src/MethodWarpsCache.cs#L498) 直接创建桥接 | B1 已在创建事件访问器时获取同一个转换器，调用时只转换一次。覆盖 event.single、event.pair、environment.close。订阅和换域管理仍由各自的环境负责 |

## 数值选择的证据与边界

A 的生成代码对两个重载使用相同的两个 LUA_TNUMBER 检查，先命中 int 分支。B 的 [ObjectCheckers](../vendor/Tencent-xLua/Assets/XLua/Src/ObjectCasters.cs#L42) 对 int 和 double 也接受 number，MethodWrap.Call 选第一个通过检查的候选。在本次声明顺序下，两条路径对小数调用均返回整数 0。C 的三个 Player 都返回 double 3.75。

当前保留 [call.numeric 的两组观测](../reports/P0.md)。业务版本与依赖行为未确认，不能把任一侧静默设为所有脚本的默认规则。后续在同一调用点追加整数边界、nil、派生对象和表，再验证缓存失效。只有绑定入口决定候选次序与数值范围，后端没有修改重载优先级的入口。

## 进入执行器前必须补齐的证据

- 夹具中的 Signatures、IntCalls、DoubleCalls 是业务方法内的观测，能确认成员实际被调用。它们无法确认绑定次数。P1 应分别记录候选选择、缓存命中、执行前回退以及业务进入次数。
- 缓存命中仍需校验影响匹配的值。试匹配不能调用 setter、创建永久引用或执行回调。业务进入后，异常只允许沿当前调用返回。
- B1 不提供通用绑定器。字段、索引器、运算符、构造、扩展方法和惰性成员的统一注册，仍需实现和单独验收。
