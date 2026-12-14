# XZLua

这是独立的 Unity 对照工程。先读 [开发计划](PLAN.md)、[首轮结果](reports/P0.md)和 [绑定入口记录](docs/binding.md)。当前保留原版 xLua 与旧 ZXLua 对照，B1 是用于验证事件修正的独立实验。

## 重跑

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

现有 ZXLua 对照固定到 `36385f975020b0196109441da81f17b7ab2ac6e4` 加 36 项已跟踪改动和 5 项新增验收材料及测试。归档 [zxlua-overlay.zip](baselines/zxlua-overlay.zip) 包含二进制补丁和变更文件的实际字节。其余文件从该提交读取。恢复后检查全部 869 个文件及原工程生产指纹。初次冻结命令为 `python -B -X utf8 tools/freeze.py D:\workspace\zxlua <新的外部目录>`，只有工作区仍与锁文件相符时才可重新冻结。
