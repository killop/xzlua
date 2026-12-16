"""Collect independently calibrated GC60 Player runs and validate the saved evidence."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import zipfile

import bench60
import extended
import gc60
import interop
import report
import upstream
from freeze import ROOT, check, sha
from gc60 import MODES, PROFILES
from workdirs import TEST_ROOT, work_directory

CASES = [str(i) for i in range(1, 61)]
ROWS = ['empty', 'single', 'positive', 'collected', 'setup', *CASES, 'dynamic', 'typed']
STEPS = {'single': 1, 'setup': 1, '38': 3, '39': 4, '59': 4, '60': 128}
PROCESSES = 5
CHANNELS = {'release': ('bytes',), 'dev': ('bytes', 'events'), 'editor': ('events',)}


def validate_run(mode, run, sustained=False):
    check(set(run) == {*CHANNELS[mode], 'memory'}, 'missing or unexpected GC channel')
    for channel in CHANNELS[mode]:
        rows = run[channel]
        check(list(rows) == ROWS, 'missing or reordered samples')
        for key, values in rows.items():
            check(len(values) == (1 if key == 'setup' else 5) and
                  all(type(v) is int and v >= 0 for v in values), f'{mode} {key} invalid samples')
        check(max(rows['empty']) == 0, mode + ' empty control allocated')
        if channel == 'events':
            check(max(map(max, rows.values())) < 16384, 'GC.Alloc capacity exceeded')
            check(rows['single'] == [1]*5 and rows['positive'] == [1000]*5,
                  'GC.Alloc controls')
        else:
            check(min(rows['single']) > 0 and min(rows['positive']) >= 64000, 'byte controls')
        for key in ('collected', 'dynamic'):
            check(min(rows[key]) >= (64000 if channel == 'bytes' else 1000),
                  f'{mode} {key} missing allocations')
    expected = 17 if mode == 'release' else 0
    check(len(run['memory']) == expected, 'incomplete retention series')
    for i, point in enumerate(run['memory']):
        check(len(point) == 11 and all(type(v) is int for v in point) and point[0] == i and
              min(point[1:7]) > 0 and point[7:9] == [0,0],
              'unexpected stack, registry or heap sample')
        count, elapsed = point[9:]
        if i == 0:
            check(count == 0 and elapsed == 0, 'missing stress baseline')
        else:
            prev = run['memory'][i-1]
            check(count > prev[9] and count % 32 == 0 and elapsed >= prev[10], 'stress progress')
            if sustained:
                check(elapsed >= 18750*i, 'insufficient stress duration')
            else:
                check(count == 32*i, 'stress batch count')


def parse(path, mode, sustained=False):
    version, editor, debug = report.marker(path, 'XZMODE').split('|')
    check(version == report.UNITY and editor == str(mode == 'editor') and
          debug == str(mode != 'release'), 'incorrect GC host or Unity version')
    check(report.marker(path, 'XZRESULT') == 'gc60-ok', 'incomplete or failed GC suite')
    run = {k: {} for k in CHANNELS[mode]}
    run['memory'] = []
    for line in path.read_text('utf-8-sig', errors='replace').splitlines():
        if line.startswith('XZMEM|'):
            run['memory'].append(list(map(int, line.split('|')[1:])))
        elif line.startswith('XZGC|'):
            _, key, n, counts, events = line.split('|')
            check(int(n) == STEPS.get(key, 1000), 'incorrect iteration count ' + key)
            for channel, csv in [('bytes', counts), ('events', events)]:
                values = list(map(int, csv.split(',')))
                if channel in run:
                    check(key not in run[channel], 'duplicate GC row ' + key)
                    run[channel][key] = values
                else:
                    check(values == [-1]*(1 if key == 'setup' else 5), 'unexpected counter')
    validate_run(mode, run, sustained)
    return run


def fixture(mode):
    return {k: sha(v.encode()) for k, v in gc60.sources(mode == 'dev').items()}


def stamp(out, profile, mode, bench):
    assets = out/'project/Assets'
    check(report.marker(out/'build.log','XZBUILD').split('|')[1:] == ['IL2CPP','Release','Minimal'],
          'wrong IL2CPP build settings')
    check(report.marker(out/'install.log','XZINSTALL') == report.UNITY, 'Unity version')
    for name, digest in fixture(mode).items():
        check(sha((assets/name).read_bytes()) == digest, f'{profile} stale input: {name}')
    plugin = out/'bin/Control_Data/Plugins/x86_64/xlua.dll'
    check(sha(plugin.read_bytes()) == sha((assets/'Plugins/x86_64/xlua.dll').read_bytes())
          == bench['dll'], 'unexpected GC plugin ' + profile)
    gen = {k:v for k,v in report.files(assets/'XLua/Gen').items() if k.endswith('.cs')}
    check(gen == bench['generated'], 'generated bindings differ from Bench60 ' + profile)
    if profile == 'A':
        upstream.verify()
        for name, digest in report.files(upstream.VENDOR/'Assets/XLua/Src').items():
            check(sha((assets/'XLua/Src'/name).read_bytes()) == digest, 'control drift ' + name)
    else:
        archive, _ = interop.package(ROOT/'dist', profile)
        with zipfile.ZipFile(archive) as z:
            for name in z.namelist():
                if name.endswith(('.cs','.dll','.lua','.bytes','.txt')):
                    check(z.read(name) == (out/'project'/name).read_bytes(), 'package drift ' + name)
    return sha((out/'bin/GameAssembly.dll').read_bytes())


def run_player(out, path, mode, sustained=False):
    check(not path.exists(), 'use a new run directory')
    env = dict(os.environ, TEMP=str(path.parent), TMP=str(path.parent), TMPDIR=str(path.parent))
    subprocess.run([out/'bin/Control.exe', '-batchmode', '-nographics', '-logFile', path] + (['-gcSoak'] if sustained else []),
                   env=env, cwd=out/'bin', timeout=600 if sustained else 240, check=True)
    return parse(path, mode, sustained)


def soak(work, group):
    check(work.is_relative_to(TEST_ROOT.resolve()), 'put GC samples below test/')
    player = work/'release'/group
    binary = player/'bin/GameAssembly.dll'
    digest = sha(binary.read_bytes())
    folder = work/'soak'/group
    folder.mkdir(parents=True, exist_ok=False)
    print('soak',group,flush=True)
    run_player(player,folder/(digest+'.log'),'release',sustained=True)
    check(sha(binary.read_bytes()) == digest, 'soak build changed')
    print('soak complete',group,flush=True)


def inputs():
    return {mode: fixture(mode) for mode in MODES}


def validate(doc):
    check(doc['unity'] == report.UNITY and doc['fixture'] == inputs(), 'stale probe inputs')
    check(doc['iterations'] == {k: STEPS.get(k, 1000) for k in ROWS}, 'invalid workload counts')
    check(tuple(doc['profiles']) == PROFILES, 'missing profile')
    comparison = json.loads((ROOT/'reports/bench60.json').read_text('utf8'))
    extended.trials(comparison)
    bench = comparison['core']['stamps']
    packages = json.loads((ROOT/'reports/validation.json').read_text('utf8'))['profiles']
    for g, item in doc['profiles'].items():
        check(item['plugin'] == bench[g]['dll'], 'plugin drift')
        check(item['package'] == (None if g == 'A' else packages[g]['sha256']), 'package drift')
        check(set(item['assemblies']) == set(MODES) and len(set(item['assemblies'].values())) == 2 and
              all(len(digest) == 64 for digest in item['assemblies'].values()),
              'need separate Release and Development builds')
        validate_run('release',item['soak'],sustained=True)
        for mode in CHANNELS:
            check(len(item[mode]) == (1 if mode == 'editor' else PROCESSES), 'incomplete runs')
            for run in item[mode]:
                validate_run(mode, run)


def collect(work, target):
    check(work.is_relative_to(TEST_ROOT.resolve()) and target.is_relative_to(work),
          'put GC samples below test/')
    target.mkdir(parents=True, exist_ok=False)
    bench = json.loads((ROOT/'reports/bench.json').read_text('utf8'))['stamps']
    doc = dict(unity=report.UNITY, fixture=inputs(), iterations={k:STEPS.get(k,1000) for k in ROWS},
               profiles={})
    for g in PROFILES:
        builds = {m:stamp(work/m/g, g, m, bench[g]) for m in MODES}
        package = None if g == 'A' else interop.package(ROOT/'dist', g)[1]['sha256']
        doc['profiles'][g] = dict(plugin=bench[g]['dll'], package=package, assemblies=builds,
                                  editor=[parse(work/'dev'/g/'editor.log','editor')], dev=[], release=[])
        log = work/'soak'/g/(builds['release']+'.log')
        doc['profiles'][g]['soak'] = parse(log,'release',sustained=True)
    # Do not include first launches made during parallel Unity builds.
    for i in range(PROCESSES):
        for g in PROFILES[i:] + PROFILES[:i]:
            for mode in MODES:
                print(i+1, g, mode, flush=True)
                result = run_player(work/mode/g, target/f'{i+1}-{g}-{mode}.log', mode)
                doc['profiles'][g][mode].append(result)
    for g, item in doc['profiles'].items():
        for mode in MODES:
            check(item['assemblies'][mode] == stamp(work/mode/g,g,mode,bench[g]), 'binary changed')
    validate(doc)
    return doc



def samples(item, mode, key, channel=None):
    column = channel or ('bytes' if mode == 'release' else 'events')
    return [v for run in item[mode] for v in run[column][key]]


def nonzero(item, mode):
    return [key for key in CASES if any(samples(item, mode, key))]


def ids(keys):
    return '、'.join(f'{int(k):02}' for k in keys) or '无'


def fmt(value):
    return f'{value:,.3f}'.rstrip('0').rstrip('.')


def markdown(doc):
    validate(doc)
    groups = doc['profiles']
    lines = [
        '# Win64 GC 分配与回收验证', '',
        f'Unity {doc["unity"]}，Windows x64，IL2CPP Release 编译，Minimal 裁剪。'
        '复用 [Bench60](Bench60.md) 的调用体、插件及生成绑定。[原始采样](gc60.json) · [复现方法](../README.md#gc60)',
        '',
        '## 预热后全部样本为零的项目数', '',
        'Editor 和 Development 两列统计主线程 GC.Alloc 事件，非开发版 Release 统计进程累计分配字节。'
        '任一轮出现正值，整项就不计入该列的零分配项。', '',
        '| 版本 | Editor / 60 | Development / 60 | Release / 60 | Release 出现分配的编号 |',
        '| --- | ---: | ---: | ---: | --- |',
    ]
    for g, item in groups.items():
        counts = [str(60-len(nonzero(item, m))) for m in ('editor','dev','release')]
        lines.append('| ' + ' | '.join([g+' '+bench60.NAMES[g], *counts, ids(nonzero(item, 'release'))])+' |')
    lines += [
        '', '## Release 逐项数据', '',
        '每格为每次迭代的中位字节数。括号给出 25 次采样中出现分配的批次数，全部为零或全部为正时省略。'
        '单次后台分配也会进入进程总量，偶发正值不能单独归因到某个方法。'
        '第 38 项按一次递归任务计，第 39、59 项按帧计，第 60 项按 20 次伤害一批计。', '',
        '| 编号 | 用例 | 每轮迭代 | ' + ' | '.join(PROFILES) + ' |',
        '| ---: | --- | ---: |' + ' ---: |'*len(PROFILES)
    ]
    for k, title in zip(CASES, bench60.TITLES, strict=True):
        n = doc['iterations'][k]
        cells = []
        for g in PROFILES:
            data = samples(groups[g], 'release', k)
            value = fmt(median(data)/n)
            count = sum(v > 0 for v in data)
            cells.append(value + (f' ({count}/{len(data)})' if 0 < count < len(data) else ''))
        lines.append(f'| {int(k):02} | {title} | {n} | ' + ' | '.join(cells) + ' |')
    intermittent = []
    for g,item in groups.items():
        for key in CASES:
            batch = samples(item,'release',key)
            if min(batch) == 0 < max(batch):
                positive = [value for value in batch if value]
                processes = sum(any(r['bytes'][key]) for r in item['release'])
                intermittent.append(f'| {g} | {int(key):02} | {processes}/5 | {len(positive)}/25 | '
                                    f'{min(positive):,} 至 {max(positive):,} |')
    if intermittent:
        lines += ['', '### 偶发正值', '',
                  '| 版本 | 编号 | 出现分配的进程 | 出现分配的批次 | 非零批次分配量范围（B） |',
                  '| --- | ---: | ---: | ---: | ---: |', *intermittent]
    lines += [
        '', '## 主线程事件与额外对照', '',
        '编号列列出任一批次出现 GC.Alloc 的项目。动态与强类型两组均对同一个加一函数调用 1,000 次并核对结果。'
        '表内调用数据已折算到每次，取各批中位数。脚本初始化包括加载脚本和创建业务对象，单独测一次，未包含创建 LuaEnv。', '',
        '| 版本 | Editor 编号 | Development 编号 | 动态 Call 事件/次（开发版） | Call B/次 | Func B/次 | 脚本初始化 B |',
        '| --- | --- | --- | ---: | ---: | ---: | ---: |'
    ]
    for g,item in groups.items():
        row = [g, ids(nonzero(item,'editor')), ids(nonzero(item,'dev'))]
        for mode,key in [('dev','dynamic'),('release','dynamic'),('release','typed'),('release','setup')]:
            row.append(fmt(median(samples(item,mode,key))/doc['iterations'][key]))
        lines.append('| ' + ' | '.join(row) + ' |')
    lines += [
        '', '## 强制回收与引用余额', '',
        '每个 Release 进程先预热，再记录 17 个检查点。首末之间运行 512 批，每批包含标量、向量、字典和字符串各 4,096 次，'
        '事件订退与触发各 64 次、千实体更新一帧、代理调用和 LuaTable 引用获取与释放。'
        '每个检查点执行 Lua 全量回收、托管回收、等待终结器和 LuaEnv.Tick。', '',
        '以下列出 5 个进程各自末次减首次的范围。托管堆使用 GC.GetTotalMemory(false)，Lua 堆使用 LuaEnv.Memroy。'
        '进程私有内存包含原生、托管与引擎分配，无法据此单独判定原生泄漏。', '',
        '| 版本 | 回收后 Lua KiB 变化 | 回收后托管 KiB 变化 | 回收后进程私有 KiB 变化 | Lua 栈差 / 测试引用余额 | 环境关闭 |',
        '| --- | ---: | ---: | ---: | --- | --- |'
    ]
    for g,item in groups.items():
        series = [run['memory'] for run in item['release']]
        row = [g]
        for col,unit in [(4,1),(5,1024),(6,1024)]:
            diffs = [(s[-1][col] - s[0][col])/unit for s in series]
            row.append(f'{fmt(min(diffs))} 至 {fmt(max(diffs))}')
        lines.append('| ' + ' | '.join(row) + ' | 0 / 0 | 5/5 |')
    lines += [
        '', '## 持续运行', '',
        '同一批 Release 程序另起进程并行施压。每 32 批执行一次回收，记录 17 个检查点。各版本按时长运行，完成批数不同。'
        '全程变化取末次减首次，后半程取末次减第 9 个检查点。峰值为检查点采样的最大值。此次运行与串行对照分开保存。', '',
        '| 版本 | 秒 | 批数 | 回收后 Lua KiB 变化 | 回收后托管 KiB 变化 | 回收后私有 KiB 变化 | 后半程私有 KiB 变化 | 回收前私有峰值 MiB | 栈差 / 引用余额 |',
        '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |'
    ]
    for g,item in groups.items():
        points = item['soak']['memory']
        row = [g, fmt(points[-1][10]/1000), fmt(points[-1][9])]
        for col,unit in [(4,1),(5,1024),(6,1024)]:
            row.append(fmt((points[-1][col]-points[0][col])/unit))
        row.append(fmt((points[-1][6] - points[8][6])/1024))
        row.append(fmt(max(p[3] for p in points)/1048576))
        lines.append('| ' + ' | '.join(row) + ' | 0 / 0 |')
    lines += [
        '', '## 测量范围', '',
        '- 每个版本各运行 5 个全新 Release 进程和 5 个 Development 进程，交错串行执行。每项预热两批，再测五批。Editor 各运行一次。扩展用例另用原始迭代数校验返回值。',
        '- Release 与 Development 在测试工程中读取 Boehm GC_get_heap_usage_safe 的累计总量，包含分配器对齐开销。主线程事件仅在 Editor 和 Development 使用。两种口径均先验证空循环、单次分配、1,000 次分配和分配后强制回收。',
        '- #26 包含订阅和退订，#27 每批有一次订阅与退订，#57 和 #58 在采样前挂接监听器。#47 使用轮换的 128 个键。缓存命中情况可能随进程改变。',
        '- 原始 memory 每行按顺序记录序号、回收前 Lua KiB / 托管 B / 进程私有 B、回收后三个同口径数值、栈差、指定对象的注册表引用余额、累计批次和经过的毫秒数。',
        '- 结果仅覆盖列出的预热用例和有限时长压力测试。未覆盖移动平台、全业务负载、按线程累计字节或长期泄漏排查。', ''
    ]
    return '\n'.join(lines)


def evidence_json(doc):
    # Keep one compact array per set of measurements, with readable profile boundaries.
    import re
    return re.sub(r'\[\s+[-0-9,\s]+\]', lambda m: ''.join(m[0].split()),
                  json.dumps(doc, indent=2)) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, default=TEST_ROOT/'gc60')
    parser.add_argument('--runs', default='samples')
    parser.add_argument('--reuse-soak', action='store_true', help='reuse this build’s completed five-minute logs')
    args = parser.parse_args()
    work = work_directory(args.work)
    target = (work/args.runs).resolve()
    check(target.is_relative_to(work) and not target.exists(), 'choose a fresh run directory under --work')
    if not args.reuse_soak:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(len(PROFILES)) as pool:
            list(pool.map(lambda g: soak(work,g), PROFILES))
    doc = collect(work, target)
    (target/'gc60.json').write_text(evidence_json(doc), encoding='utf8', newline='\n')
    (target/'GC60.md').write_text(markdown(doc), encoding='utf8', newline='\n')
    print(target/'GC60.md')


if __name__ == '__main__':
    main()
