"""Generate the case table from all runs without rounding before comparison."""
import json
from pathlib import Path
from race import compare, GROUPS, ROOT

def render(doc):
    medians,results=compare(doc['runs'])
    rows=[
        '# Win64 IL2CPP 40 项对照',
        '',
        'Unity 2022.3.62f2，Release，Minimal，Windows x64。每个版本单独构建，使用相同的 BenchRunner 和 BenchTypes。每个进程先预热，再对每项取 5 次计时的中位数。7 个版本交错运行 8 轮，每项最终值为 8 个进程中位数的中位数。',
        '',
        '版本含义和构建方式见 [README](../README.md)。[完整原始数据](bench.json)保存每轮耗时、净堆变化、二进制摘要、生成文件和执行顺序。[调用验证](validation.json)另存 6 份独立结果。所有版本计时前均通过事件和游戏负载校验，计时中均检测接口代理结果。',
        '',
        '## 严格逐项判定',
        '',
        '候选耗时严格小于对照才计胜。相同计为平。耗时比为 40 项比值的几何平均，低于 1 表示耗时下降。单项值保留四位小数用于显示，按原始中位数判定。',
        '',
        '| 候选 / 对照 | 赢 | 平 | 输 | 耗时比 | 赢的项目 |',
        '| --- | ---: | ---: | ---: | ---: | --- |',
    ]
    for name,r in results.items():
        faster=', '.join(f'{i:02}' for i,v in enumerate(r['ratios'],1) if v<1) or '无'
        rows.append(f"| {name} | {r['wins']} | {len(r['ties'])} | {len(r['slower'])} | {r['timeRatio']:.3f} | {faster} |")
    rows+=['','## 每项中位耗时','',
        '计时单位为 ns。第 38 项按递归调用任务计，第 39 项按帧计，第 40 项按一次命中计。其他项按原夹具每次迭代计。','',
        '| 用例 | '+' | '.join(GROUPS)+' |','| --- |'+' ---: |'*len(GROUPS)]
    for i,label in enumerate(doc['labels']):
        rows.append('| '+label+' | '+' | '.join(f'{medians[p][i]:.4f}' for p in GROUPS)+' |')
    rows+=['','## 解释范围','',
        'C0 是旧工程标准 Lua 的普通分发。C1、C2 使用旧工程 ZLuaVM。D、E1、E2 使用 xLua 的对象及引用管理。E1、E2 没有开启旧工程的 userdata 内联向量布局，不能把两组的差值只归因于 JIT。纯 Lua 循环与跨语言调用分别列出。',
        '',
        '基准中的 GC.GetTotalMemory 仅报告前后净变化。Editor 的 GC.Alloc 另设空循环与正例，Release Player 没有通过分配计数正例。此报告不能证明 Player 零分配。','']
    return '\n'.join(rows)

if __name__=='__main__':
    reports=ROOT/'reports'
    (reports/'Win64.md').write_text(render(json.loads((reports/'bench.json').read_text('utf8'))),
                                    encoding='utf8',newline='\n')
