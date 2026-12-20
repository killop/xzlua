# XZLua 原生插件编译指导（Build Guide）

本仓库统一通过 [tools/native.py](../tools/native.py)（以及 Linux 专用的 [tools/build_linux.py](../tools/build_linux.py)）编译原生插件。  
**请勿直接手动编译 `native/zluavm/lvm.cpp`、`lgc.cpp` 或 `native/xlua/*`**，因为构建脚本会在编译期自动注入对齐补丁、GC 写屏障和二进制合规守卫。

---

## 1. 环境准备

- **Python**：3.9+（推荐 3.12）
- **引擎档位对应参数**：
  - **`D+`（Bridge，标准 Lua 5.3.5 + 原生桥）**：加 `--standard`
  - **`E1`（AOT，ZLuaVM 解释器，默认推荐，全平台可用）**：不加 `--standard`、不加 `--jit`
  - **`E2`（JIT，ZLuaVM + Native JIT，仅 Win64 / macOS / Linux / Android）**：加 `--jit`（iOS / PS5 受 W^X 限制禁止启用）
- **常用可选开关**：
  - `--compat-51`：启用 `-DXZLUA_COMPAT_5_1`（Lua 5.1 / OpenResty LuaJIT 兼容层，含 `table.new/clear/isempty/isarray/nkeys/clone` 等）
  - `--no-luasocket`：裁剪 LuaSocket
  - `--restricted`：强制启用商店/主机合规守卫（禁用 `popen`/`system`/`dlopen` 等）

---

## 2. Windows x64（`xlua.dll`）

### 方式 A：Clang-CL + LLD ThinLTO（官方正式包默认，推荐）

在 Win64 上使用 Clang-CL 会自动解锁 `ZLUA_USE_COMPUTED_GOTO=1` 与 ThinLTO，相比 MSVC `/LTCG` 在 E1 上平均再快 **~16.5%**、E2 再快 **~12.3%**。

**工具链要求**：
- 安装 Visual Studio 2022 / VS 18（勾选 **使用 C++ 的桌面开发** + **适用于 Windows 的 C++ Clang 工具**），**或**安装官方 [LLVM](https://releases.llvm.org/) 20+（需包含 `clang-cl.exe` 和 `lld-link.exe`）。
- 脚本会自动按版本从高到低探测 VS 内置 LLVM、`PATH`、`C:\Program Files\LLVM\bin`，也可通过环境变量 `XZLUA_CLANG_CL` 手动指定 `clang-cl.exe` 路径。

**编译命令（在仓库根目录执行）**：

```powershell
# D+ (Bridge)
python -B tools/native.py build/win64/bridge --standard --clang-cl

# E1 (AOT, 默认推荐)
python -B tools/native.py build/win64/aot --clang-cl

# E2 (Native JIT)
python -B tools/native.py build/win64/jit --jit --clang-cl
```

> 如需关闭 ThinLTO 加快本地调试编译速度，可追加 `--no-lto`。  
> 如需开启 Lua 5.1 / LuaJIT 兼容层，在命令末尾追加 `--compat-51`。

### 方式 B：MSVC `cl.exe`（`/O2 /Ob2 /Ot /GL /LTCG`，无需安装 Clang）

只要本机装有 Visual Studio C++ 构建工具，脚本会自动通过 `vswhere` 加载 `vcvars64.bat`：

```powershell
python -B tools/native.py build/win64/bridge --standard
python -B tools/native.py build/win64/aot
python -B tools/native.py build/win64/jit --jit
```

产物位于 `build/win64/<engine>/xlua.dll`。

---

## 3. Android（`libxlua.so`，ARM64 & x86_64）

**工具链要求**：Android NDK（推荐 r23+，支持 16 KB 页对齐与 API 21+）。可通过 `--ndk <NDK根目录>` 或环境变量 `ANDROID_NDK_HOME` 指定。

```powershell
# ARM64-v8a
python -B tools/native.py build/android-arm64/bridge --standard --target android-arm64 --ndk C:\path\to\ndk
python -B tools/native.py build/android-arm64/aot               --target android-arm64 --ndk C:\path\to\ndk
python -B tools/native.py build/android-arm64/jit    --jit      --target android-arm64 --ndk C:\path\to\ndk

# x86_64（模拟器）
python -B tools/native.py build/android-x86_64/bridge --standard --target android-x86_64 --ndk C:\path\to\ndk
python -B tools/native.py build/android-x86_64/aot               --target android-x86_64 --ndk C:\path\to\ndk
python -B tools/native.py build/android-x86_64/jit    --jit      --target android-x86_64 --ndk C:\path\to\ndk
```

---

## 4. macOS Universal2（`xlua.bundle`）与 iOS ARM64（`libxlua.a`）

**工具链要求**：macOS 宿主机 + Xcode Command Line Tools。

```bash
# iOS ARM64 静态库（W^X 限制：仅支持 D+ 和 E1，不支持 --jit）
python3 -B tools/native.py build/ios/bridge --standard --target ios-arm64
python3 -B tools/native.py build/ios/aot               --target ios-arm64

# macOS Universal2 (arm64 + x86_64)
python3 -B tools/native.py build/macos/bridge --standard --target macos-universal --version 0.2.32
python3 -B tools/native.py build/macos/aot               --target macos-universal --version 0.2.32
python3 -B tools/native.py build/macos/jit    --jit      --target macos-universal --version 0.2.32
```

---

## 5. Linux x86_64（`libxlua.so`，兼容 GLIBC <= 2.28）

建议在 `quay.io/pypa/manylinux_2_28_x86_64` 容器或兼容 Linux 环境中执行（一次性编出 D+ / E1 / E2 三引擎并跑完 ELF 符号门禁）：

```bash
python3 -B tools/build_linux.py build/linux --stage out/linux
```

产物位于 `out/linux/{bridge,aot,jit}/libxlua.so`。

---

## 6. PS5 / Prospero（`libxlua.a` 或 `.prx`）

**工具链要求**：Sony Prospero SDK（通过 `--sdk <SDK根目录>` 或 `SCE_PROSPERO_SDK_DIR` 指定）。受 W^X 限制仅支持 D+ / E1，默认裁剪 LuaSocket：

```powershell
# 静态库（默认）
python -B tools/native.py build/ps5/aot --target ps5 --sdk C:\path\to\prospero_sdk

# PRX 动态库
python -B tools/native.py build/ps5/aot-prx --target ps5 --prx --sdk C:\path\to\prospero_sdk
```

---

## 7. 替换到 UPM 包与验证

将新编译的二进制合入 UPM 包并刷新校验指纹：

```bash
# 示例：将新编好的 Win64 E1 DLL 覆盖进 UPM 包
python -B tools/funplus_upm.py --overlay dist/0.2.32/com.funplus.xzlua E1 win64 build/win64/aot/xlua.dll

# 刷新 validation.json 并执行完整性/二进制合规校验
python -B tools/funplus_upm.py --refresh-validation dist/0.2.32/com.funplus.xzlua
python -B tools/funplus_upm.py --verify dist/0.2.32/com.funplus.xzlua
```

运行本地全量一档验证（含 3 引擎 16 套件 ASan 压测、托管差分、Fuzzer 等）：

```powershell
python -B tools/run_tests.py --tier 1
```
