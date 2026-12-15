"""Build the offline xLua comparison from both raw, independently timed suites."""
import argparse
import csv
import io
import json
import statistics as stats
from pathlib import Path

import extended
from freeze import ROOT, check
from race import GROUPS, MATCHED
from summary import budget

NAMES = {
    'A': '腾讯 xLua', 'C0': 'ZXLua 标准', 'C1': 'ZXLua AOT', 'C2': 'ZXLua JIT',
    'D': 'XZLua 原插件', 'D+': 'XZLua 标准桥接', 'E1': 'XZLua AOT', 'E2': 'XZLua JIT'
}
CATEGORIES = [
    ('成员访问', [1,2,3,4,5,6,7,41,42]),
    ('向量与结构体', [8,9,10,11,12,13,14,15,16,54,55,56]),
    ('方法与重载', [17,18,19,20,21,22,43,44,45]),
    ('字符串', [46,47,48,49]),
    ('集合', [23,24,25,50,51,52,53]),
    ('事件', [26,27,57,58]),
    ('C# 调 Lua', [28,29,30,31,32,33,34,35]),
    ('纯 Lua', [36,37,38]),
    ('游戏负载', [39,40,59,60]),
]
TITLES = [
    '实例整数字段读','实例整数字段写','实例整数属性读','实例整数属性写','短字符串字段读','静态整数字段读','经命名空间读静态字段',
    'Vector3 字段读','Vector3 三参数构造','Vector3 加法','Vector3 实例方法','Transform.position 写后读',
    '自定义 Vec3 字段读','自定义 Vec3 构造','自定义 Vec3 加法','自定义 Vec3 实例方法',
    '双整数实例方法','对象参数','短字符串参数','双整数静态方法','整数重载','含 out 参数的方法',
    '数组固定下标读写','List 固定下标读','字典固定键读','订阅与退订','事件回调',
    '双整数委托','Vector3 委托','自定义 Vec3 委托','字符串委托','LuaTable 读整数','LuaTable 写整数',
    'LuaFunction 双整数调用','接口代理','整数运算','浮点运算','递归 Fib(24)','千实体位置更新','RPG 单次伤害',
    '两个实例交替读字段','字段与属性串联读写','复用方法并显式传入实例','整数与字符串交替重载','out 结果传入下一次调用',
    '四个汉字传入 C#','128 个短字符串轮换','中英文字符串字段交替写读','128 字节字符串传入 C#',
    '数组循环下标写读','List 循环下标写读','字典四键轮换读','字典已有键写后读',
    'Vector3 加法、调用与分量求和','自定义 Vec3 加法、调用与分量求和','修改位置分量并回写复读',
    '单次事件触发四个监听器','事件回调中再调 C#','筛选千实体位置','20 次伤害含字典加成',
]
UNITS = {38:('ms/次',1e6),39:('μs/帧',1e3),59:('μs/帧',1e3),60:('μs/批',1e3)}
SUITES = [('全部 60 项',range(60)),('原 40 项',range(40)),('新增 20 项',range(40,60))]


def prepare(doc):
    runs = extended.trials(doc)
    check(len(TITLES)==60 and sorted(i for _, ids in CATEGORIES for i in ids)==list(range(1,61)),
          'category coverage')
    rows = []
    for i,title in enumerate(TITLES,1):
        samples = {g:[run[g][i-1] for run in runs] for g in GROUPS}
        group = next(key for key,ids in CATEGORIES if i in ids)
        unit, scale = UNITS.get(i,('ns/次',1))
        rows.append(dict(id=i, title=title, category=group, unit=unit, scale=scale,
                         ns={g:stats.median(times) for g,times in samples.items()}, samples=samples))
    start = {g:stats.median(r[g]['startupMs'] for r in doc['core']['runs']) for g in GROUPS}
    return dict(rows=rows, names=NAMES, startup=start)


def compare(rows, group, base):
    ratios = [r['ns'][group]/r['ns'][base] for r in rows]
    steady = sum(all(x<y for x,y in zip(r['samples'][group],r['samples'][base],strict=True))
                 for r in rows)
    return (stats.geometric_mean(ratios),sum(x<1 for x in ratios),ratios.count(1),
            sum(x>1 for x in ratios),steady)


def xlua_gaps(rows, group):
    # A tie, even if it formats as 1.00x, is not a win.
    check([r['id'] for r in rows] == list(range(1,61)), 'need all 60 cases')
    return [r['id'] for r in rows if r['ns'][group] >= r['ns']['A']]


def budgets(rows):
    # Budget thresholds are defined in ns, before any display-unit conversion.
    check([r['id'] for r in rows] == list(range(1,61)), 'budget needs the ordered 60 cases')
    return {g:budget([r['ns'][g] for r in rows], [r['ns'][b] for r in rows],
                     compare(rows,g,b)[0]) for g,b in MATCHED}


def speed_label(v):
    # Keep small gains and losses distinguishable from the baseline.
    return f'{v:.3f}×' if v != 1 and round(v,2) == 1 else f'{v:.2f}×'


def speed_rows(rows):
    for row in rows:
        ns = row['ns']
        yield row['id'], row['title'], [ns['A']/ns[g] for g in NAMES]


def speed_csv(data):
    out = io.StringIO()
    writer = csv.writer(out,lineterminator='\n')
    writer.writerow(['编号','用例',*[f'{name} (×)' for name in NAMES.values()]])
    for i,title,factors in speed_rows(data['rows']):
        writer.writerow([i,title,*[f'{v:.8f}' for v in factors]])
    return '\ufeff'+out.getvalue()


def csv_report(data):
    out = io.StringIO()
    writer = csv.writer(out,lineterminator='\n')
    writer.writerow(['编号','用例','分类','套件','版本','名称','中位耗时(ns)','耗时/腾讯xLua','快于腾讯xLua的轮数',
                     *[f'第{i}轮(ns)' for i in range(1,9)]])
    for row in data['rows']:
        for g,name in NAMES.items():
            v = row['ns'][g]
            count = sum(x<y for x,y in zip(row['samples'][g],row['samples']['A'],strict=True))
            writer.writerow([row['id'],row['title'],row['category'],'原40' if row['id']<=40 else '新增20',
                             g,name,f'{v:.8f}',f"{v/row['ns']['A']:.8f}",count,*[f'{x:.8f}' for x in row['samples'][g]]])
    return '\ufeff'+out.getvalue()


def markdown(data):
    rows = data['rows']
    lines = ['# Win64 · 腾讯 xLua、ZXLua 与 XZLua 的 60 项对照','',
             '[可切换对照的完整报告](Bench60.html) · [倍数 CSV](Bench60-speed.csv) · [逐轮 CSV](Bench60.csv) · [原始数据](bench60.json) · [复现步骤](../README.md#bench60)','',
             'Unity 2022.3.62f2，Windows x64，IL2CPP Release，Minimal 裁剪。各组均使用同一套用例。速度倍数 = 基准中位耗时 ÷ 对比版本中位耗时。2.00× 表示耗时减半，0.50× 表示耗时翻倍。综合倍数取各项的等权几何平均，启动耗时单列。','',
             '## 综合速度（腾讯 xLua = 1.00×）','',
             '| 版本 | 全部 60 项 | 原 40 项 | 新增 20 项 | 胜 / 平 / 负 | 8 轮均快 | 启动 ms |',
             '| --- | ---: | ---: | ---: | ---: | ---: | ---: |']
    for g,name in NAMES.items():
        values = [compare([rows[i] for i in ids],g,'A') for _,ids in SUITES]
        changes = ' | '.join(speed_label(1/v[0]) for v in values)
        _,w,t,l,q = values[0]
        scores = f'{w} / {t} / {l} | {q}' if g!='A' else '— | —'
        lines.append(f"| {name}（{g}） | {changes} | {scores} | {data['startup'][g]:.3f} |")
    lines+=['','## 逐项速度（腾讯 xLua = 1.00×）','',
            '| 编号 | 用例 | '+' | '.join(NAMES.values())+' |','| ---: | --- |'+' ---: |'*len(NAMES)]
    for i,title,factors in speed_rows(rows):
        vals = ' | '.join(speed_label(v) for v in factors)
        lines.append(f'| {i:02} | {title} | {vals} |')
    lines+=['','## 与 ZXLua 同模式比较（对应 ZXLua 版本 = 1.00×）','',
            '| 版本 | 全部 60 项 | 原 40 项 | 新增 20 项 | 胜 / 平 / 负 | 8 轮均快 | 落后编号 |',
            '| --- | ---: | ---: | ---: | ---: | ---: | --- |']
    for g,b in MATCHED:
        changes = ' | '.join(speed_label(1/compare([rows[i] for i in ids],g,b)[0]) for _,ids in SUITES)
        _,w,t,l,q = compare(rows,g,b)
        ids = ', '.join(f"{r['id']:02}" for r in rows if r['ns'][g]>r['ns'][b]) or '无'
        if l>32:
            ids = f'共 {l} 项，见逐项表'
        lines.append(f'| {g} / {b} | {changes} | {w} / {t} / {l} | {q} | {ids} |')
    lines+=['','## 60 项性能预算','',
            '按[计划第 5 节](../PLAN.md)逐项比较同模式的未舍入中位数。增加超过 5% 且至少 0.5 ns 时告警。增加超过 10% 且至少 1 ns，或综合耗时增加超过 3% 时阻止替换。单项全胜另行统计。','',
            '| 对照 | 告警数 | 超限数 | 判定 | 单项超限编号 |',
            '| --- | ---: | ---: | --- | --- |']
    verdicts = budgets(rows)
    for g,b in MATCHED:
        warnings,blocks,blocked = verdicts[g]
        ids = ', '.join(f'{i:02}' for i in blocks) or '无'
        lines.append(f"| {g} / {b} | {len(warnings)} | {len(blocks)} | {'阻止' if blocked else '通过'} | {ids} |")
    lines+=['','## 各类速度（腾讯 xLua = 1.00×）','',
            '| 分类 | '+' | '.join(list(NAMES)[1:])+' |','| --- |'+' ---: |'*7]
    for key,ids in CATEGORIES:
        subset = [rows[i-1] for i in ids]
        changes = ' | '.join(speed_label(1/compare(subset,g,'A')[0]) for g in list(NAMES)[1:])
        lines.append(f'| {key}（{len(ids)}） | {changes} |')
    lines+=['','## 测量与解读','',
            '- A 使用腾讯 xLua v2.1.16，开启逐类型生成。D 使用相同的上游插件配合 XZLua 托管绑定。D+ 使用标准 Lua 解释器和共享原生桥接。C0 是 ZXLua 标准版。C1 与 E1 使用 ZLuaVM 解释执行，C2 与 E2 启用 Native JIT。不同虚拟机的差异也会影响纯 Lua 耗时。',
            '- 两套分别启动独立进程，每套按相同顺序交错 8 轮。每轮预热后计时 5 次取中位数，再对 8 轮取中位数。每个版本各占每个出场位置一次。启动指创建 LuaEnv 并执行原基准脚本。',
            '- 原 40 项重跑了[原始夹具](../bench/BenchRunner.cs)，额外执行事件和游戏负载预检。[新增 20 项](../extras/extended.lua)通过相同二进制的脚本入口运行，在 Lua 循环两端调用 System.Diagnostics.Stopwatch，每个计时样本都校验返回值。两套的测量边界不同，分列展示。扩展成绩不修改原 40 项验收规则。',
            '- 单项按未舍入的中位数计胜负，8 轮均快要求对应每轮都快。单位为每次迭代的耗时，批量、帧和递归用例单独标注。综合结果不能直接换算为游戏帧率。','',
            '## 逐项中位数','',
            '| 编号 | 用例 | 单位 | '+' | '.join(NAMES)+' |','| ---: | --- | --- |'+' ---: |'*8]
    for r in rows:
        vals = ' | '.join(f"{r['ns'][g]/r['scale']:.4f}" for g in NAMES)
        lines.append(f"| {r['id']:02} | {r['title']} | {r['unit']} | {vals} |")
    return '\n'.join(lines)+'\n'


def render(doc):
    data = prepare(doc)
    payload = json.dumps(data,separators=(',',':'),ensure_ascii=False).replace('<','\\u003c')
    template = (ROOT/'extras/report.html').read_text('utf8')
    return {'Bench60.md':markdown(data), 'Bench60.csv':csv_report(data),
            'Bench60-speed.csv':speed_csv(data),
            'Bench60.html':template.replace('@@DATA@@',payload)}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path,nargs='?',default=ROOT/'reports/bench60.json')
    parser.add_argument('--out',type=Path,default=ROOT/'reports')
    parser.add_argument('--check',nargs='+',choices=[g for g,_ in MATCHED],
                        help='Return 2 if any selected host exceeds the existing budget over 60 cases')
    parser.add_argument('--beat-xlua',nargs='+',choices=[g for g,_ in MATCHED],
                        help='Require every selected host to beat Tencent xLua in all 60 cases')
    args=parser.parse_args()
    given = args.source.read_text('utf8')
    doc = json.loads(given)
    outputs = render(doc)
    args.out.mkdir(parents=True,exist_ok=True)
    for name,body in {**outputs,'bench60.json':given}.items():
        (args.out/name).write_text(body,encoding='utf8',newline='\n')
    print('Generated 60-case report',args.out)
    if args.check or args.beat_xlua:
        rows = prepare(doc)['rows']
        verdicts = budgets(rows)
        failed = [g for g in args.check or [] if verdicts[g][2]]
        if failed:
            print('60-case performance budget exceeded:', *failed)
        for g in args.beat_xlua or []:
            gaps = xlua_gaps(rows,g)
            print(g, 'vs Tencent xLua:', 60-len(gaps), '/ 60 wins')
            if gaps:
                print('Tied or slower:', *gaps)
                failed.append(g)
        if failed:
            raise SystemExit(2)
