"""Generate the case table from all runs without rounding before comparison."""
import json
import statistics
from pathlib import Path
from race import compare, GROUPS, MATCHED, ROOT

def budget(candidate,baseline,ratio):
    warnings,blocks=[],[]
    for i,(new,old) in enumerate(zip(candidate,baseline,strict=True),1):
        if new>old*1.05 and new-old>=0.5:
            warnings.append(i)
        if new>old*1.10 and new-old>=1:
            blocks.append(i)
    return warnings,blocks,bool(blocks or ratio>1.03)

def consistent(samples, pair):
    candidate,control=pair.split('/')
    quicker,slower=[],[]
    for i in range(40):
        differences=[row[candidate]['ns'][i]-row[control]['ns'][i] for row in samples]
        if max(differences)<0:
            quicker.append(i+1)
        if min(differences)>0:
            slower.append(i+1)
    return quicker,slower


def render(doc):
    medians,results=compare(doc['runs'])
    rows=[
        '# Win64 IL2CPP 40 项对照',
        '',
        'Unity 2022.3.62f2，Release，Minimal，Windows x64。每个版本单独构建，使用相同的 BenchRunner 和 BenchTypes。每个进程先预热，再对每项取 5 次计时的中位数。8 个版本交错运行 8 轮，每项最终值为 8 个进程中位数的中位数。',
        '',
        '版本含义和构建方式见 [README](../README.md)。[完整原始数据](bench.json)保存每轮耗时、净堆变化、二进制摘要、生成文件和执行顺序。[调用验证](validation.json)另存 8 份独立结果。所有版本计时前均通过事件和游戏负载校验，计时中均检测接口代理结果。',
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
    rows+=['','## 逐轮一致性','',
        '同一轮内比较两个进程的每项中位数。只有 8 轮都严格更快或都严格更慢才列为方向一致，其余包含平局和顺序变化。这项统计只说明重复性，不改变逐项判定和替换门槛。','',
        '| 对照 | 8 轮均快 | 8 轮均慢 | 其余 | 8 轮均慢的项目 |',
        '| --- | ---: | ---: | ---: | --- |']
    for name in results:
        quick,slow=consistent(doc['runs'],name)
        ids=', '.join(f'{i:02}' for i in slow) or '无'
        rows.append(f'| {name} | {len(quick)} | {len(slow)} | {40-len(quick)-len(slow)} | {ids} |')
    rows+=['','## 替换门槛','',
        '按[计划第 5 节](../PLAN.md)和旧工程同模式比较。告警包含所有超过 5% 且至少增加 0.5 ns 的项。单项超过 10% 且至少增加 1 ns，或整体耗时比超过 1.03 就阻止替换。严格逐项全胜另行判定。','',
        '| 对照 | 告警数 | 单项阻止数 | 替换判定 | 单项阻止编号 |',
        '| --- | ---: | ---: | --- | --- |']
    for candidate,baseline in MATCHED:
        pair = candidate + '/' + baseline
        warnings,blocks,blocked=budget(medians[candidate],medians[baseline],results[pair]['timeRatio'])
        failures=', '.join(f'{i:02}' for i in blocks) or '无'
        verdict='阻止' if blocked else '通过'
        rows.append(f'| {pair} | {len(warnings)} | {len(blocks)} | {verdict} | {failures} |')
    rows+=['','## 构建和启动','',
        '启动计时覆盖创建 LuaEnv 和执行基准脚本，取 8 个进程报告的 StartupMs 中位数。构建秒数包含 Unity 构建步骤，有并发影响。Wrap 数仅统计 xLua 生成的逐类型业务文件。','',
        '| 配置 | 启动 ms | 构建 s | 业务 Wrap |',
        '| --- | ---: | ---: | ---: |']
    for group in GROUPS:
        startup=statistics.median(row[group]['startupMs'] for row in doc['runs'])
        stamp=doc['stamps'][group]
        wraps=len(stamp['wraps']) if 'wraps' in stamp else '不适用'
        rows.append(f"| {group} | {startup:.3f} | {stamp['buildSeconds']:.1f} | {wraps} |")
    rows+=['','## 每项中位耗时','',
        '计时单位为 ns。第 38 项按递归调用任务计，第 39 项按帧计，第 40 项按一次命中计。其他项按原夹具每次迭代计。','',
        '| 用例 | '+' | '.join(GROUPS)+' |','| --- |'+' ---: |'*len(GROUPS)]
    for i,label in enumerate(doc['labels']):
        rows.append('| `'+label+'` | '+' | '.join(f'{medians[p][i]:.4f}' for p in GROUPS)+' |')
    rows+=['','## 解释范围','',
        'A 为开启逐类型生成的原版 xLua。C0 是旧工程标准 Lua 的普通分发。C1、C2 使用旧工程 ZLuaVM。D、D+、E1、E2 使用 xLua 的对象及引用管理。D 保留原版插件，D+ 在标准 Lua 5.3.5 上接入共享原生桥接，保持向量别名语义。E1、E2 共用内联向量、受限字段布局和调用计划，E1 关闭 Native JIT，E2 开启。两者和旧工程的对象布局及签名覆盖范围不同。纯 Lua 循环与跨语言调用分别列出。',
        '',
        '基准中的 GC.GetTotalMemory 仅报告前后净变化。Editor 和[独立的 High Development Player](high.json) 的 GC.Alloc 另设空循环与正例，Release Player 没有通过分配计数正例。此报告不能证明 Player 零分配。','']
    return '\n'.join(rows)

if __name__=='__main__':
    reports=ROOT/'reports'
    (reports/'Win64.md').write_text(render(json.loads((reports/'bench.json').read_text('utf8'))),
                                    encoding='utf8',newline='\n')
