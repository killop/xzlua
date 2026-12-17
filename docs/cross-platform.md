# XZLua 六端跨平台集成与构建指南（Windows / macOS / Linux / Android / iOS / PS5）

本文档说明 XZLua 在 **Windows、macOS、Linux、Android、iOS、PS5** 六个 IL2CPP 平台及 Unity Editor 上的原生层 ABI、W^X/TRC 合规、UPM 多平台插件打包与业务侧注意事项。

## 1. 六端矩阵总览

| 平台 | 架构 / 64 位 ABI | 允许 JIT？ | 推荐档位 | 原生插件形态 | C# `DllImport` 库名 | IL2CPP 元数据解析方式 |
|---|---|---|---|---|---|---|
| **Windows** | `x86_64` / Win64 MSVC | 允许 | `E1` / `E2` / `D+` | `Runtime/Plugins/x86_64/xlua.dll` | `"xlua"` | `GetModuleHandleW(L"GameAssembly.dll")` |
| **macOS** | `arm64 + x86_64` Universal2（AAPCS64 + SysV AMD64） | 允许（公证需 entitlement） | `E1`（免授权）或 `E2` | `Runtime/Plugins/macOS/xlua.bundle` | `"xlua"` | `dlopen("GameAssembly.dylib", RTLD_NOLOAD)` -> `RTLD_DEFAULT` |
| **Linux** | `x86_64` / SysV AMD64（`manylinux_2_28`，`GLIBC <= 2.28`） | 允许 | `E1` / `E2` / `D+` | `Runtime/Plugins/Linux/x86_64/libxlua.so` | `"xlua"` | `dlopen("GameAssembly.so", RTLD_NOLOAD)` -> `RTLD_DEFAULT` |
| **Android** | `arm64-v8a` / AAPCS64（`x86_64` 可选；16 KB 页对齐；32 位 `armeabi-v7a` 自动降级 C#） | 允许 | `E1` / `E2` / `D+` | `Runtime/Plugins/Android/libs/arm64-v8a/libxlua.so` | `"xlua"` | `dlopen("libil2cpp.so", RTLD_NOLOAD)` -> `RTLD_DEFAULT` |
| **iOS** | `arm64` / AAPCS64 | **禁止（W^X）** | **`E1`** 或 `D+` | `Runtime/Plugins/iOS/libxlua.a`（静态库） | `"__Internal"` | `dlsym(RTLD_DEFAULT, ...)` |
| **PS5** | `x86_64` / SysV AMD64 | **禁止（W^X）** | **`E1`** 或 `D+` | `Runtime/Plugins/PS5/libxlua.a`（静态库）或 PRX | `"__Internal"`（静态）/ `"xlua"`（PRX） | `XZLUA_STATIC_IL2CPP` 静态表 / `sceKernelDlsym`（PRX）/ `xzlua_set_symbol_resolver` |

## 2. W^X 禁 JIT 护栏与六端选型建议

- **编译期 + 打包期双保险**：`native/zluavm/zlua_vm_config.h` 与 `native/platform.h` 均在 `TARGET_OS_IPHONE`、`TARGET_OS_TV`、`__PROSPERO__`（PS5）、`__ORBIS__`（PS4）、`__SWITCH__`、`__EMSCRIPTEN__`、Xbox 下对 `ZLUA_VM_NATIVE_JIT != 0` 触发编译错误；Unity 侧 `XZLuaEngineSwitcher.ValidateBuildTarget` 采用**显式 JIT 平台白名单**（仅放行 Win64 / macOS / Linux / Android / LinuxHeadlessSimulation，其余所有现有与未来受限主机/移动/WebGL 平台默认拦截 `E2`）；`tools/native.py` 也会在调用编译器前直接拒绝 `--target ios-arm64 --jit` 与 `--target ps5 --jit`。
- **macOS 公证（Notarization）**：
  - 选 **`E1`（AOT ZLuaVM）** 或 **`D+`** 无需任何 JIT 权限，可直接通过 Hardened Runtime 公证。
  - 若 macOS 启用 **`E2`（JIT）**，App 签名 entitlements 必须包含 `<key>com.apple.security.cs.allow-jit</key><true/>`（Apple Silicon `MAP_JIT` 已在 `zlua_jit.cpp` 支持）。
- **省心跨端方案**：
  - **全六端统一 `E1`**：同一套 VM 与内联 `zvec3`，零 JIT 审核风险，60/60 零分配，P99 帧耗时比 ZLua 低 **8.2×**（`0.0347 ms` vs `0.2861 ms`）。
  - **高算力组合**：Windows / macOS / Linux / Android 用 `E2`，iOS / PS5 用 `E1`（共享同一套 ZLuaVM 字节码、内联向量和 C# 绑定层，仅开关 JIT 宏）。

## 3. 12 字节结构体三套 64 位 ABI、惰性探针与 32 位门控

- `native/host.cpp` 对 12 字节值类型按三套 64 位 ABI 精确区分：
  - **Win64 MSVC**：所有 12 字节结构体走隐式 `sret` + 隐式指针。
  - **AAPCS64（Android / iOS / macOS ARM64）**：3×`float` HFA（`Vector3` / `Vec3`）走浮点寄存器 `s0–s2`；3×`int32` POD12 走通用寄存器 `x0–x2`。
  - **System V AMD64（Linux / PS5 x86_64 / macOS Intel x86_64）**：3×`float` 走 SSE 寄存器 `xmm0–xmm1`；3×`int32` POD12 走通用寄存器 `rsi/rdx` 与 `rax/rdx`。
- **惰性运行时自检保险丝（`0x7FF`）**：仅当 `XZRuntimeOptions.EnableNativeFastPath == true` 且首个 `LuaEnv` 初始化时，`ScalarHost.EnsureNativeAbiVerified()`（双检锁线程安全）先通过 `[DllImport("__Internal")] xzlua_il2cpp_get_pcall` 将编入 `GameAssembly`/`libil2cpp` 的院内异常蹦床（`XZLuaIl2CppGuard.cpp`）注册给 `xlua`，再调用 `xzlua_probe_abi` + `xzlua_probe_invoke` 实测全部符号、字段偏移、数组头、`MethodInfo` 偏移 0 调用、`Vector3` HFA、`Pod12` 调用，以及**院内 `Il2CppExceptionWrapper` 异常捕获与 RTTI 匹配**（`AbiProbeTarget.ThrowSentinel()`，全通过返回 `abiMask = 0x7FF` / `2047`）。任一项不匹配自动降级到统一 C# 共享路径；若在首个 `LuaEnv` 前关闭 `EnableNativeFastPath = false`，则彻底跳过探针（`abiMask == 0`）。
- **对象池生命周期与 32 位门控**：`layout.cpp` 要求 `sizeof(void*) == 8`，且对象池 `Replace`/`Remove`/`Clear`/`Tick` 统一经 `retireCachedSlot`（`xzlua_retire_slot`）单点失效借用指针。`ScalarHost.EnsureNativeAbiVerified()` 与 `MethodCatalog` 在运行时首先检查 `IntPtr.Size == 8`，32 位 Android（`armeabi-v7a`）自动安全跳过 64 位原生快路径并走 C# 共享实现（如需在 32 位包保留强类型托管字段委托，可在 32 位构建的 Scripting Define Symbols 中定义 `XZLUA_MANAGED_FIELDS`）。

## 4. iOS App Store 与 PS5 TRC 合规（禁用 API 与 LuaSocket 裁剪）

- **禁用系统调用移除**：`tools/native.py` 在 `ios-arm64` 与 `ps5` 目标上：
  - **绝不定义** `LUA_USE_POSIX` 或 `LUA_USE_DLOPEN`（不引入 `popen`/`pclose` 与 Lua `package.loadlib` 的 `dlopen`）。
  - 对 `liolib` / `loslib` 强制前置 `native/platform_lua_restricted.h` 并定义 `LUA_USE_IOS`，彻底消除 `popen`、`pclose`、`system`、`tmpnam`、`mkstemp`、`tmpfile` 符号引用（不修改冻结的上游 Lua 5.3.5 或 ZLuaVM 源码）。
- **LuaSocket 裁剪开关（`XLUA_NO_LUASOCKET`）**：
  - PS5 目标默认关闭 LuaSocket（原生层跳过 `luasocket/*` 与 `posix_usocket.c` 并传 `-DXLUA_NO_LUASOCKET`；C# 层在 `UNITY_PS5` 或定义了 `XLUA_NO_LUASOCKET` 时跳过 `luaopen_socket_core` 与 `AddBuildin("socket*")`）。
  - 其余平台如需瘦身或合规裁剪 LuaSocket，同样只需在编译插件时传 `--no-luasocket` 并在 Unity Scripting Define Symbols 添加 `XLUA_NO_LUASOCKET`。

## 5. 各端构建与 UPM 多平台插件合入

### 原生插件编译命令（`tools/native.py` 与 `tools/build_linux.py`）

```powershell
# Win64（Windows + Visual Studio）
python -B tools/native.py test/out/win64-aot --target win64            # E1
python -B tools/native.py test/out/win64-jit --target win64 --jit      # E2
python -B tools/native.py test/out/win64-std --target win64 --standard # D+

# Android ARM64 & x86_64（Windows / macOS / Linux + Android NDK r23b+，自动启用 16 KB 页对齐与同余校验）
python -B tools/native.py test/out/and-arm64-aot --target android-arm64
python -B tools/native.py test/out/and-arm64-jit --target android-arm64 --jit
python -B tools/native.py test/out/and-arm64-std --target android-arm64 --standard
python -B tools/native.py test/out/and-x64-aot   --target android-x86_64
python -B tools/native.py test/out/and-x64-jit   --target android-x86_64 --jit
python -B tools/native.py test/out/and-x64-std   --target android-x86_64 --standard

# Linux x86_64（推荐 quay.io/pypa/manylinux_2_28_x86_64 容器，自动 strip 并强制校验 GLIBC <= 2.28 / CXXABI <= 1.3.11）
python3 -B tools/build_linux.py test/out/linux --stage test/out/linux-stage

# iOS ARM64 静态库（macOS + Xcode，自动开启 App Store 合规头，禁止 --jit）
python3 -B tools/native.py test/out/ios-aot --target ios-arm64
python3 -B tools/native.py test/out/ios-std --target ios-arm64 --standard

# macOS Universal2 Bundle（macOS + Xcode，arm64 + x86_64，自动 strip -x 并写入版本）
python3 -B tools/native.py test/out/mac-aot --target macos-universal --version 0.2.20
python3 -B tools/native.py test/out/mac-jit --target macos-universal --jit --version 0.2.20

# PS5 静态库（需在受控私有环境安装 Sony Prospero SDK 并设置 SCE_PROSPERO_SDK_DIR，默认裁剪 LuaSocket 且禁止 --jit）
python -B tools/native.py test/out/ps5-aot --target ps5
python -B tools/native.py test/out/ps5-std --target ps5 --standard
# 如需 PS5 PRX 动态库而非静态链接 libxlua.a：加 --prx，并在 Unity PS5 定义 XZLUA_PS5_PRX
```

### PS5 符号对接模式说明（无 `dlopen`/`dlsym`）

1. **静态链接模式（默认推荐）**：使用 `libxlua.a` 与 Unity PS5 IL2CPP 主程序静态链接，`tools/native.py` 默认开启 `-DXZLUA_STATIC_LIB -DXZLUA_STATIC_IL2CPP=1`，通过 `platform.h` 的静态表直接解析所需 `il2cpp_*` API（不强依赖 `mono_gc_register_root`，若不可用则自动降级到 `il2cpp_gc_alloc_fixed` 或托管槽池）。
2. **PRX 动态库模式**：编译时传 `--prx`（开启 `XZLUA_PS5_USE_PRX=1`，内部走 `std::call_once` 保护的 Sony `sceKernelDlsym`），Unity 侧定义 `XZLUA_PS5_PRX` 使 `DllImport` 切回 `"xlua"` / `"GameAssembly"`。
3. **自定义注入**：任何模式均支持在初始化 `LuaEnv` 前调用导出符号 `xzlua_set_symbol_resolver(void* (*fn)(const char*))` 注入自定义解析器。

### UPM 多平台插件合入与 `.meta` 自动生成

`dist/0.2.20/com.funplus.xzlua` 已内置 Win64、Android ARM64/x86_64（16 KB 页对齐 + 同余）、iOS ARM64、macOS Universal2、Linux x86_64（`GLIBC <= 2.28` / `CXXABI <= 1.3.11`）全部 5 端公开平台真机预编译插件及严格 `PluginImporter` `.meta`。要在受控私有构建机上合入受 NDA 保护的 PS5 插件或替换任意平台插件（`win64` / `android-arm64` / `android-x86_64` / `ios-arm64` / `macos-universal` / `linux-x86_64` / `ps5`），使用 `tools/funplus_upm.py --overlay` 并刷新校验清单（切勿对统一包 `com.funplus.xzlua` 使用旧版 `tools/upm.py --overlay`）：

```powershell
python -B tools/funplus_upm.py --overlay dist/0.2.20/com.funplus.xzlua D+ ps5 path/to/bridge/libxlua.a
python -B tools/funplus_upm.py --overlay dist/0.2.20/com.funplus.xzlua E1 ps5 path/to/aot/libxlua.a
python -B tools/funplus_upm.py --refresh-validation dist/0.2.20/com.funplus.xzlua
```

> **NDA 隔离原则**：PS5 构建产物绝对不要提交到公开仓库或公共 UPM 包中，仅在受控内网 CI 中通过 `--overlay ... ps5` 合并后出包。

## 6. 非底层但六端最易踩的业务侧差异

1. **文件系统大小写敏感**：Windows 与默认 APFS macOS 不区分大小写，**Android APK/OBB、Linux 与 PS5 严格区分大小写**。Lua `require("ui.LoginPanel")` 与磁盘路径大小写必须完全一致，建议在 CI 中加入 `require` 大小写静态检查。
2. **ARM64 FMA 与 x86_64 SSE 末位 1 ULP 差异**：ARM64 硬件融合乘加（FMA）与 x86_64 SSE 在极少数复杂浮点表达式末位可能相差 1 ULP。普通表现/UI/数值无感，但**帧同步（Lockstep）核心战斗逻辑不应依赖 Lua `number` 浮点运算**，应使用定点数或统一 C# 确定性数学库。
