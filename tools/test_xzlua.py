"""Replay the XZLua evidence and fail closed on misreported cases or probes."""
import json
import unittest
from pathlib import Path

import acceptance
import deliver
import evidence
import package
import native
import race
import summary
from workdirs import scratch
from freeze import sha

ROOT = package.ROOT


class CandidateChecks(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((ROOT/'reports/validation.json').read_text('utf8'))

    def test_standard_host_uses_one_collector_with_shared_finalizer(self):
        with scratch() as tmp:
            source, files = native.standard_sources(Path(tmp))
            self.assertEqual([p for p in files if p.name=='lgc.c'], [Path(tmp)/'lgc.c'])
            self.assertEqual([p for p in files if p.parent!=source], [Path(tmp)/'lauxlib.c',Path(tmp)/'lgc.c',Path(tmp)/'lobject.c',Path(tmp)/'lvm.c'])
            laux = (Path(tmp)/'lauxlib.c').read_text('utf8')
            self.assertIn('#include "xz_alloc.h"', laux)
            self.assertIn('xzlua_newstate()', laux)
            self.assertEqual(laux, native.patch_slab_newstate((source/'lauxlib.c').read_text('utf8')))
            lobj = (Path(tmp)/'lobject.c').read_text('utf8')
            self.assertEqual(lobj.replace('case LUA_OPSHR: return luaV_shiftl(v1, intop(-, 0, v2));',
                                          'case LUA_OPSHR: return luaV_shiftl(v1, -v2);'),
                             (source/'lobject.c').read_text('utf8'))
            gc = (Path(tmp)/'lgc.c').read_text('utf8')
            # Both hooks run at upstream collection points.
            self.assertEqual(gc.count('xzlua_sweep_text(g);'),1)
            self.assertIn('  xzlua_sweep_text(g);\n  luaS_clearcache(g);',gc)
            self.assertEqual(gc.count('xzlua_udata_free(G(L), gco2u(o));'),1)
            original = gc.replace('  xzlua_sweep_text(g);\n','').replace('#include "finalizer.h"\n','').replace(
                '  if (xzlua_finish_packed(L,tm,&v)) return;\n','').replace(
                'xzlua_udata_free(G(L), gco2u(o)); ','')
            self.assertEqual(original,(source/'lgc.c').read_text('utf8'))
            for path in (Path(tmp)/'lgc.c', ROOT/'native/zluavm/lgc.cpp'):
                self.assertEqual(path.read_text('utf8').count('xzlua_finish_packed('),1)

    def test_shared_dispatch_preserves_lua_instructions(self):
        source = (ROOT/'vendor/lua-5.3.5/lvm.c').read_text('utf8')
        prepared = native.standard_dispatch(source)
        with self.assertRaises(ValueError):
            native.standard_dispatch(source.replace('vmcase(OP_ADD)', 'vmcase(OTHER)'))
        for vm in (prepared, (ROOT/'native/zluavm/lvm.cpp').read_text('utf8')):
            for label in ('dispatch','add','sub','call','return','loop'):
                self.assertEqual(vm.count('xz_'+label+':'), 1)
            for name, ops in [('TERM', ('MUL','DIV','IDIV','MOD')), ('SUM', ('ADD','SUB'))]:
                for op in ops:
                    body = vm.split('vmcase(OP_'+op+')',1)[1].split('vmcase(',1)[0]
                    self.assertEqual(body.count('XZ_FINISH_'+name+'();'), 1)
        # Removing only the dispatch changes must recover upstream byte for byte.
        recovered = prepared.replace('#include "arithmetic.h"\n','').replace('  xz_dispatch:\n','')
        cache_patch = (
            '\n  else if (p->sizeupvalues == 0) {\n'
            '    p->cache = ncl;\n'
            '    luaC_objbarrier(L, p, ncl);\n'
            '  }'
        )
        self.assertEqual(recovered.count(cache_patch), 1)
        recovered = recovered.replace(cache_patch, '')
        for label in ('add','sub','call','return','loop'):
            recovered = recovered.replace('\n      xz_'+label+':','')
        recovered = recovered.replace('XZ_FINISH_TERM();','vmbreak;').replace('XZ_FINISH_SUM();','vmbreak;')
        for write in (0,1):
            hook = ('\n      if (ttisfulluserdata(t) && ttisshrstring(key) && ttisCclosure(tm) &&'
                    '\n          !L->hookmask && xzlua_try_member(L, clCvalue(tm), t, key, val, %d)) return;' % write)
            self.assertEqual(recovered.count(hook),1)
            recovered = recovered.replace(hook,'')
        recovered = recovered.replace('tm = luaT_gettmbyobj(L, t, TM_NEWINDEX);\n      if (ttisnil(tm))',
                                      'if (ttisnil(tm = luaT_gettmbyobj(L, t, TM_NEWINDEX)))')
        recovered = recovered.replace('setivalue(ra, luaV_shiftl(ib, intop(-, 0, ic)));',
                                      'setivalue(ra, luaV_shiftl(ib, -ic));')
        for anchor in ('TM_INDEX);','TM_NEWINDEX)))','if (!isblack(p))'):
            with self.assertRaises(ValueError):
                native.standard_dispatch(source.replace(anchor,'other'))
        self.assertEqual(recovered,source)

    def test_automatic_builds(self):
        import interop
        import report
        import upstream
        doc = json.loads((ROOT/'reports/automatic.json').read_text('utf8'))
        self.assertEqual(report.UNITY, doc['unity'])
        self.assertEqual(upstream.SHA, doc['upstream'])
        self.assertEqual(interop.CASES, doc['cases'])
        import sources
        from matrix import CANDIDATES
        release = json.loads((ROOT/'reports/acceptance.json').read_text('utf8'))
        current = acceptance.current_build()
        self.assertEqual(current['native']['inputs'],acceptance.ledger_native_inputs())
        for g,engine in CANDIDATES.items():
            plugin = current['native']['dlls'][engine] if engine else release['profiles'][g]['plugin']
            self.assertEqual(current['profiles'][g]['plugin'],plugin)
        builds = doc['profiles']
        self.assertEqual(set(builds), {'D','D+','E1','E2'})
        self.assertEqual(len({builds[g]['marker'] for g in ('D+','E1','E2')}), 1)
        for g,item in builds.items():
            with self.subTest(group=g):
                engine=CANDIDATES[g]
                self.assertEqual(item['plugin'],release['native']['dlls'][engine] if engine
                                 else sha((upstream.VENDOR/'Assets/Plugins/x86_64/xlua.dll').read_bytes()))
                self.assertRegex(item['marker'], '^XZLuaBindings_[0-9A-F]{64}$')
                self.assertRegex(item['package'], '^[0-9a-f]{64}$')
                for host in ('editor','play','repeat','player'):
                    self.assertEqual(item[host], {'coroutine':273,'main':273})
                generated = set(item['generated'])
                self.assertTrue({'link.xml','DelegatesGensBridge.cs','XZSignatures.g.cs'} <= generated)
                self.assertEqual({f for f in generated if f.endswith('Wrap.cs')}, {'EnumWrap.cs'})
                self.assertEqual(12, len([f for f in generated if f.endswith('.cs')]))
                # test_clean_package reconstructs every managed input byte-for-byte.
                expected = release['profiles'][g]
                for name in ('package','plugin','content'):
                    self.assertEqual(item[name],expected[name])
                self.assertEqual(item['install'],'local')

    def test_clean_package(self):
        with scratch() as temp:
            target = Path(temp)
            package.assemble(target)
            src = target/'Assets/XLua/Src'
            stamps=acceptance.source_stamps()
            scripts={p.relative_to(target/'Assets').as_posix():sha(p.read_bytes()) for p in src.rglob('*.cs')}
            self.assertEqual(set(stamps['D']),set(scripts))
            # Reapply all native bridge patches before comparing the script layout.
            vm=target/'vm'
            package.assemble(vm,target/'Assets/Plugins/x86_64/xlua.dll')
            scripts={p.relative_to(vm/'Assets').as_posix():sha(p.read_bytes())
                     for p in (vm/'Assets/XLua/Src').rglob('*.cs')}
            for engine in ('D+','E1','E2'):
                self.assertEqual(set(stamps[engine]) | {'XLua/Src/XZLua/XZNativeApi.cs'}, set(scripts))
            pool = Path('XLua/Src/ObjectTranslatorPool.cs')
            self.assertEqual((target/'Assets'/pool).read_bytes(), (vm/'Assets'/pool).read_bytes())
            self.assertFalse((src.parent/'Gen').exists())
            self.assertTrue((src/'XZLua/Binding.cs').exists())
            self.assertIn('RegisterScalar', (src/'ObjectTranslator.cs').read_text('utf-8-sig'))
            self.assertNotIn('GenWrap(wraps, save_path)',(src/'Editor/Generator.cs').read_text('utf-8-sig'))
            self.assertIn('events.Apply', (src/'MethodWarpsCache.cs').read_text('utf-8-sig'))
            with self.assertRaises(FileExistsError):
                package.assemble(target)

    def test_generated_signature_count_requires_methods(self):
        members = "    Construct<T>();\n    Event<T>();\n"
        with self.assertRaisesRegex(ValueError, 'missing generated method'):
            race.generated_signatures(members)
        methods = "factory = Function<T>;\n factory = Procedure;\n factory = ResultPair<T>;"
        self.assertEqual(5, race.generated_signatures(members + methods))

    def test_probes(self):
        self.assertEqual(set(self.doc['profiles']),set(race.CANDIDATES))
        for profile,meta in self.doc['profiles'].items():
            self.assertEqual(set(meta['runs']),{'editor','player'})
            for host,run in meta['runs'].items():
                deliver.validate_demand(run["demand"])
                deliver.validate(profile,host,run['raw'],run['counters'])

    def test_backends_share_generated_signatures(self):
        high = json.loads((ROOT/'reports/high.json').read_text('utf8'))
        for profile in race.CANDIDATES:
            with self.subTest(profile=profile):
                bench = json.loads((ROOT/'reports/bench.json').read_text('utf8'))
                build = bench['stamps'][profile]
                original = build['generated'].pop('XZSignatures.g.cs')
                with self.assertRaisesRegex(ValueError, 'signature'):
                    evidence.verify(bench, self.doc, high)
                build['generated']['XZSignatures.g.cs'] = '0' * 64
                with self.assertRaisesRegex(ValueError, 'signature mismatch'):
                    evidence.verify(bench, self.doc, high)
                build['generated']['XZSignatures.g.cs'] = original
                build['signatures'] += 1
                with self.assertRaisesRegex(ValueError, 'signature mismatch'):
                    evidence.verify(bench, self.doc, high)

    def test_mixed_builds_are_rejected(self):
        bench=json.loads((ROOT/'reports/bench.json').read_text('utf8'))
        high=json.loads((ROOT/'reports/high.json').read_text('utf8'))
        high['profiled']['D']['summary']=self.doc['profiles']['E2']['sha256']
        with self.assertRaisesRegex(ValueError, 'wrong package'):
            evidence.verify(bench,self.doc,high)

    def test_wrong_workload_or_counter_schema(self):
        bench=json.loads((ROOT/'reports/bench.json').read_text('utf8'))
        high=json.loads((ROOT/'reports/high.json').read_text('utf8'))
        with self.assertRaisesRegex(ValueError, 'counter schema'):
            evidence.verify(bench,dict(self.doc,counters=self.doc['counters'][::-1]),high)
        del bench['checks']['E1']['verify']
        with self.assertRaisesRegex(ValueError, 'preflight'):
            evidence.verify(bench,self.doc,high)

    def test_missing_recorder_cannot_prove_zero_allocations(self):
        run=self.doc['profiles']['D']['runs']['player']
        with self.assertRaises(ValueError):
            deliver.validate('D','player',run['raw'],run['counters'],profiled=True)

    def test_wrong_branch_or_replay(self):
        run=self.doc['profiles']['E2']['runs']['player']
        for index,wrong in [(2,18193)]+[(i,0) for i in range(3,len(deliver.COUNTERS))]:
            counters=run['counters'].copy()
            counters[index]=wrong
            with self.subTest(index=index),self.assertRaises(ValueError):
                deliver.validate('E2','player',run['raw'],counters)
        with self.assertRaises(ValueError):
            deliver.validate('E2','player',dict(run['raw'],fractionalResult=0.0),run['counters'])

    def test_boxed_and_inline_are_distinct(self):
        report=json.loads((ROOT/'reports/high.json').read_text('utf8'))
        for profile in ('E1','E2'):
            boxed=report['boxed'][profile]
            deliver.validate(profile,'player',boxed['raw'],boxed['counters'],boxed=True)
            with self.assertRaisesRegex(ValueError,'vector path'):
                deliver.validate(profile,'player',boxed['raw'],boxed['counters'])
        report['boxed']['E1']['boxed']=False
        bench=json.loads((ROOT/'reports/bench.json').read_text('utf8'))
        with self.assertRaisesRegex(ValueError,'vector mode'):
            evidence.verify(bench,self.doc,report)

    def test_wrong_layout_and_failure_marker(self):
        case=self.doc['profiles']['E1']['runs']['editor']
        for bad in (case['counters'][:7],case['counters'][:11]+[1]+case['counters'][12:]):
            with self.assertRaises(ValueError):
                deliver.validate('E1','editor',case['raw'],bad)
        with scratch() as tmp:
            log=Path(tmp)/'player.log'
            log.write_text('XZFAIL|failed\nXZPLAN|1|1|18192|0|1|0|0\nXZLAYOUT|1|1|1|1|1\n')
            with self.assertRaises(ValueError):
                deliver.read_counters(log)

    def test_standard_bridge_cannot_claim_jit_or_inline_vectors(self):
        for host, sample in self.doc['profiles']['D+']['runs'].items():
            for counter in ('jitEnabled', 'machineEntries', 'compiledCalls', 'vectorWrites', 'constructorPlans'):
                bad = sample['counters'].copy()
                bad[deliver.COUNTERS.index(counter)] = 1
                with self.subTest(host=host, counter=counter), self.assertRaises(ValueError):
                    deliver.validate('D+', host, sample['raw'], bad)

    def test_native_hosts_share_sources_but_use_distinct_plugins(self):
        stamps = json.loads((ROOT/'reports/bench.json').read_text('utf8'))['stamps']
        race.verify_hosts(stamps)
        saved = stamps['D+']['dll']
        for name in ('D','E1','E2'):
            stamps['D+']['dll'] = stamps[name]['dll']
            with self.assertRaisesRegex(ValueError, 'plugin controls'):
                race.verify_hosts(stamps)
        stamps['D+']['dll'] = saved
        stamps['D+']['source'].popitem()
        with self.assertRaisesRegex(ValueError, 'managed sources'):
            race.verify_hosts(stamps)

    def test_balanced_schedule(self):
        for column in zip(*race.ORDER):
            self.assertCountEqual(column, race.GROUPS)
        for row in race.ORDER:
            self.assertCountEqual(row, race.GROUPS)

    def test_warm_call_evidence_requires_actual_player_hits(self):
        for profile, engine in race.CANDIDATES.items():
            if not engine:
                continue
            for host in ('editor','player'):
                sample=self.doc['profiles'][profile]['runs'][host]
                for name in ('textHits','frameCalls','recordCalls'):
                    with self.subTest(profile=profile,host=host,counter=name):
                        bad=sample['counters'][:]
                        bad[deliver.COUNTERS.index(name)]=int(host=='editor')
                        with self.assertRaisesRegex(ValueError,'native bindings'):
                            deliver.validate(profile,host,sample['raw'],bad)

    def test_event_hits_must_correspond_to_the_backend(self):
        for profile in race.CANDIDATES:
            for host, run in self.doc['profiles'][profile]['runs'].items():
                for name in ('eventCalls','compiledEvents'):
                    bad = run['counters'].copy()
                    index = deliver.COUNTERS.index(name)
                    bad[index] = 0 if bad[index] else 1
                    with self.subTest(profile=profile,host=host,name=name), self.assertRaisesRegex(ValueError,'event path'):
                        deliver.validate(profile,host,run['raw'],bad)
        run = self.doc['profiles']['E2']['runs']['player']
        bad = run['counters'].copy()
        bad[deliver.COUNTERS.index('compiledEvents')] = bad[deliver.COUNTERS.index('eventCalls')]+1
        with self.assertRaisesRegex(ValueError,'event path'):
            deliver.validate('E2','player',run['raw'],bad)

    def test_lingering_callback_blocks_export(self):
        for profile, meta in self.doc['profiles'].items():
            for host, run in meta['runs'].items():
                raw = dict(run['raw'], close='InvalidOperationException try to dispose a LuaEnv with C# callback!')
                with self.subTest(profile=profile, host=host), self.assertRaisesRegex(ValueError, 'environment.close'):
                    deliver.validate(profile, host, raw, run['counters'])

    def test_binding_must_be_deferred_and_prepared_once(self):
        sample = self.doc['profiles']['D']['runs']['player']['demand']
        deliver.validate_demand(sample)
        for i, value in enumerate([1, 0, 2, 0, 0, 0]):
            bad = sample.copy()
            bad[i] = value
            with self.subTest(field=i), self.assertRaisesRegex(ValueError, 'deferred binding'):
                deliver.validate_demand(bad)
        with self.assertRaises(ValueError):
            deliver.validate_demand(sample[:-1])

    def test_packed_reader_must_be_exercised_in_boxed_mode(self):
        high = json.loads((ROOT/'reports/high.json').read_text('utf8'))
        for profile in ('E1', 'E2'):
            run = high['boxed'][profile]
            bad = run['counters'].copy()
            bad[deliver.COUNTERS.index('packedBuffers')] = 0
            with self.assertRaisesRegex(ValueError, 'packed paths'):
                deliver.validate(profile, 'player', run['raw'], bad, boxed=True)

    def test_race_rejects_bad_rows(self):
        lines=['ENGINE=Win64-IL2CPP LUA=Lua 5.3','METRIC|StartupMs|1','CHECK|OK|proxyOk=True']
        lines += [f'ROW|{i:02}. case|1|0' for i in range(1,41)] + ['DONE_OK']
        race.parse('\n'.join(lines))
        for replacement in ('ROW|02. case|1|0','ROW|01. case|nan|0','ROW|01. case|0|0',''):
            lines[3]=replacement
            with self.assertRaises(ValueError):
                race.parse('\n'.join(lines))

    def test_one_loss_blocks_a_sweep(self):
        runs=[{p:dict(ns=[1.0 if p in race.CANDIDATES else 2.0]*40)
               for p in race.GROUPS} for _ in race.ORDER]
        for row in runs:
            row['E2']['ns'][13]=2.1
        _,pairs=race.compare(runs)
        observed=pairs['E2/C2']
        self.assertLess(observed['timeRatio'],1)
        self.assertEqual(observed['wins'],39)
        self.assertEqual(observed['slower'],[14])
        with self.assertRaises(ValueError):
            race.compare(runs[:-1])
        runs[0]['D']['ns'][0]=float('nan')
        with self.assertRaises(ValueError):
            race.compare(runs)

    def test_consistency_requires_all_rounds(self):
        runs=[dict(E2=dict(ns=[1,2,3]+[1]*37),C2=dict(ns=[2]*40)) for _ in race.ORDER]
        runs[-1]['E2']['ns'][0]=3
        runs[-1]['E2']['ns'][1]=1
        fast,slow=summary.consistent(runs,'E2/C2')
        self.assertEqual(fast,list(range(4,41)))
        self.assertEqual(slow,[3])

    def test_budget_is_separate_from_wins(self):
        self.assertEqual(summary.budget([10.5,10.6,11,12,0.4],[10,10,10,10,0.1],1.0),
                         ([2,3,4],[4],True))
        self.assertEqual(summary.budget([10.9],[10],1.03),([1],[],False))
        self.assertEqual(summary.budget([10.4],[10],1.04),([],[],True))

    def test_full_race(self):
        doc=json.loads((ROOT/'reports/bench.json').read_text('utf8'))
        self.assertEqual(summary.render(doc),(ROOT/'reports/Win64.md').read_text('utf8'))
        self.assertEqual(len(set(doc['labels'])),40)
        high=json.loads((ROOT/'reports/high.json').read_text('utf8'))
        evidence.verify(doc,self.doc,high)


if __name__=='__main__':
    unittest.main()
