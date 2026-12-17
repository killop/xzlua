# XZLua 四套标准测试与发版流程规范

本文档固化 XZLua 仓库的 **4 套标准测试与发版流程** 及 **版本 Tag 规范**。所有发布版本（无论「小版本」或「大版本」）在终版提交后**必须打上附注版本 Tag（`vX.Y.Z`）并推送至 `origin`**。

---

## 总览对比

| # | 流程名称 | 命令入口 | 核心定位 | 预计耗时 | 授权 / 触发规则 | 版本 Tag |
| :---: | :--- | :--- | :--- | :---: | :--- | :---: |
| **1** | **轻量级测试** | `python -B tools/run_tests.py --tier 1`（纯改 C# 加 `--managed-only`） | 日常改代码 / PR / 提交前高频自检 | **~1 分钟**（纯托管 **~30 秒**） | 默认随时执行 | 不打 |
| **2** | **小版本** | `python -B tools/release_patch.py --version X.Y.Z --execute --push` | 严格 **< 10 分钟** 自动分流快发（热修/补丁/增量优化） | **通道 A：2–3 分钟**<br>**通道 B：5–8 分钟** | 需显式 `--execute` / `--push`（默认安全 `--dry-run`） | **自动打 `vX.Y.Z` 并推送** |
| **3** | **大版本** | `python -B tools/run_tests.py --tier 2 --approve-tier2` + 云端 5 端 CI + 文档同步 + `--tag-only` | 架构升级 / 里程碑版本全量发版 | **~10–15 分钟** | 需 `--approve-tier2` 显式授权 | **强制打 `vX.Y.Z` 并推送** |
| **4** | **终极测试** | `python -B tools/run_tests.py --tier 3 --approve-tier3` | 重大里程碑 / 夜间压测 / 内存斜率与性能对标 | **1–3 小时+** | 严格仅在显式批准（`--approve-tier3`）后执行 | 按发版流程 |

---

## 1. 轻量级测试（`Tier 1`）

```powershell
# 完整轻量级测试（195+ 项，约 1 分钟）
python -B tools/run_tests.py --tier 1

# 纯 C# / Editor 改动快速子集（跳过未改动的纯 C++ 门禁，约 30 秒）
python -B tools/run_tests.py --tier 1 --managed-only
```

包含：
- 全部离线单测（补丁重放、锁源校验、UPM 结构、跨平台 ABI、历史回归及 0.2.19/0.2.20 全部审查缺陷回归）；
- **5 道地狱级本地真执行门禁**：Roslyn 24 宏跨程序集编译、Mono.Cecil 多 asmdef Hotfix 注入（含 P1-4/P2-4）、`.NET 6` 三引擎 8 线程 + M10 回归、MSVC ASan 12 套件 + 真双 DLL EH + 18,000 次混沌 Fuzz、NDK Clang `-Wall -Wextra -Werror` 7 配置；
- **6 道工业级轻量门禁**：`clang-tidy` 路径敏感静态分析、`NativeObjectStore` 属性状态机模型 + `ddmin` 自动缩减、系统化并发交错压测（32×8 销毁竞态 + `InvokeSessionEnd` 零锁泄漏）、Linux CI（[tier1-sanitizers.yml](../.github/workflows/tier1-sanitizers.yml)：Clang ASan+UBSan / TSan / QEMU ARM64 真指令执行 / `llvm-cov` 覆盖率）。

---

## 2. 小版本（`Patch Release`，严格 < 10 分钟）

```powershell
# 1. 先安全预演（默认 --dry-run，不修改任何文件，展示自动判定的通道 A/B 与预计耗时）
python -B tools/release_patch.py --version 0.2.21

# 2. 确认后执行小版本构建、测试、终版提交并自动打 Tag v0.2.21 推送
python -B tools/release_patch.py --version 0.2.21 --execute --push
```

按 `sources.fingerprint()` 与上一版 `dist/<prev>/validation.json` 自动分流：

- **通道 A（`managed-only`，2–3 分钟）** —— `native/` C/C++ 一字节未改动：
  1. 升版本号与 `.gitignore`，直接复用上一版已通过 17 项门禁的 5 端 17 份预编译插件并装配 `dist/<ver>/com.funplus.xzlua`；
  2. 跑 `run_tests.py --tier 1 --managed-only`（~30s）；
  3. 跑增量缓存 Unity `2022.3` IL2CPP 冒烟（`verify_funplus_upm.py --reuse-work --fast-e1-only`，~45–75s）；
  4. 跑 5 端 17 项二进制合规门禁 + `git archive` 摘要核验 → 提交、推送 `main`、自动创建并推送附注 Tag **`v<ver>`**。
- **通道 B（`native-parallel`，5–8 分钟）** —— 改动了 `native/` 需重编 5 端：
  1. Win64 (3) 与 Android ARM64/x86_64 (6) 并行编译 + 23 符号 / DWARF EH / 60 个 PS5 静态表校验 + 装包（~30s）；
  2. 跑完整 `run_tests.py --tier 1`（~65s）；
  3. 推送 `dist/<ver>` 触发 GitHub Actions 五端编译与 Linux Sanitizers/QEMU（~2.5–4 分钟），**同一时间本机并行执行**增量 Unity IL2CPP 验收（`verify_funplus_upm.py --reuse-work`，~1.5–2 分钟）；
  4. 两路汇合后拉取合入 `origin/ci/prebuilt-<ver>`，执行 3 项 Tier-2 校验（不重复跑 Tier 1，< 1s）+ 确定性 `.tgz` + `git archive` 核验 → 提交、推送 `main`、自动创建并推送附注 Tag **`v<ver>`**。

---

## 3. 大版本（`Major Release · Tier 2`，~10–15 分钟）

严格累计包含 **完整轻量级测试（Tier 1）** + **全量 5 端云端 CI** + **全新干净工作区（非缓存复用）真实 Unity `2022.3` IL2CPP（`E1`/`D+`/`E2` 三引擎切换、熔断开关、High 裁剪 A/B）与 Standalone Mono 实机验收** + 文档同步：

```powershell
# 推送源码触发 build-plugins.yml + tier1-sanitizers.yml 并合入 origin/ci/prebuilt-<ver> 后：
python -B tools/run_tests.py --tier 2 --approve-tier2

# 终版提交推送后打附注版本 Tag（或直接用 release_patch.py --tag-only）：
python -B tools/release_patch.py --version <X.Y.Z> --tag-only --push
```

---

## 4. 终极测试（`Ultimate · Tier 3`，1–3 小时+）

严格累计包含 **完整轻量级测试（Tier 1） + 完整大版本测试（Tier 2）**，叠加全部耗时专项：
- 809 项跨宿主（Editor Mono + IL2CPP Player）差分契约矩阵（`tools/parity.py all`）；
- 全套性能与内存 Benchmark（`Scale60` / `GC60` / 11-op 对标 ZLua / 1,200 帧 P99 / 千类型 D3D11 内存）；
- 15 分钟稳态内存斜率浸泡测试（`tools/soak_test.py`）；
- `D+`/`E1`/`E2` 三引擎结构化差分 Fuzz（`tools/diff_fuzz_gate.py` + `tools/diff_fuzzer.cpp`）；
- 关键守卫定向变异击杀审计（`tools/mutation_test.py`）。

```powershell
python -B tools/run_tests.py --tier 3 --approve-tier3
```

---

## 版本 Tag 强制规范

- **命名格式**：统一使用语义化附注标签 **`v<major>.<minor>.<patch>`**（例如 `v0.2.20`、`v0.2.21`）。
- **指向对象**：必须指向包含最终 5 端预编译插件与实机报告的终版发布 commit（而非推送触发 CI 前的中间构建 commit）。
- **防覆盖**：脚本严禁静默覆盖已存在的同名 Tag；如已打错须经人工确认后显式处理。
- **标准命令**：
  ```powershell
  python -B tools/release_patch.py --version 0.2.20 --tag-only --push
  # 等价于：
  # git tag -a v0.2.20 -m "XZLua 0.2.20"
  # git push origin refs/tags/v0.2.20
  ```
