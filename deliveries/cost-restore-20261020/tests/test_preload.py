"""Offline synthetic tests for the maintenance-only monthly report runner."""
from pathlib import Path
from types import SimpleNamespace as Obj
from tempfile import TemporaryDirectory
from unittest import TestCase, main, mock
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from test_stage_archive import export
import build_preload as build
import preload_worker as worker
from stage_archive import REPORT, FILTER, update


class MonthTests(TestCase):
    def setUp(self):
        self.scope = dict(dc='demo', user=8, lcid=2052, batch='example', system=1, policy=1,
                          currency=1, numbers={22: 'TEST'}, periods={22: [202401, 202402, 202403]})
        self.ctx = Obj(DBId='demo', UserId=8, UserLocale=Obj(LCID=2052),
                       CurrentOrganizationInfo=Obj(ID=22))
        self.request = dict(FACCTGORGID=22)
        self.snap = dict(fstate='R', fcompletedutc='time', fid='set', frequest='spec',
                         fmonth='202401', frowcount='3', ftracecount='14', fquerycount='8')
        self.stats = dict(archive_hit=True, hit=True, validated_queries=0, replay_mode='closed-period-archive',
                          set_id='set', rows=3, cached_trace_rows=14)
        self.source = ('def GetReportHeaders(filters):\n    return 1\n'
                       'def BuilderReportSqlAndTempTable(filters, tableName):\n    return 2\n')
        overrides = mock.patch.dict(vars(worker), {'_PRELOAD_SCOPE': self.scope, '_text': str})
        overrides.start()
        self.addCleanup(overrides.stop)

    def test_no_cross_context_run(self):
        worker._preload_validate_context(self.ctx, self.scope, 22)
        for key, value in [('dc','other'), ('user',77), ('lcid',1033), ('periods',{})]:
            with self.assertRaises(ValueError):
                worker._preload_validate_context(self.ctx, dict(self.scope, **{key:value}), 22)
        with self.assertRaises(ValueError):
            worker._preload_validate_context(self.ctx, self.scope, 23)

    def test_direct_read_evidence(self):
        args = (3, 202401, 'spec')
        self.assertEqual(worker._preload_proof(self.stats, *args, self.snap)['result'], 'set')
        for key, value in [('archive_hit',False), ('hit',False), ('validated_queries',1), ('set_id','wrong'),
                           ('replay_mode','replayed'), ('rows',4), ('cached_trace_rows',15)]:
            with self.assertRaises(ValueError):
                worker._preload_proof(dict(self.stats, **{key:value}), *args, self.snap)
        for key, value in [('fmonth','202402'), ('fstate','P'), ('fid','bad'), ('frequest','wrong'),
                           ('frowcount','4'), ('ftracecount','13'), ('fcompletedutc','')]:
            with self.assertRaises(ValueError):
                worker._preload_proof(self.stats, *args, dict(self.snap, **{key:value}))

    def run_worker(self, op, skip=None, cancelled=False, closed=None):
        trace = []
        def sql(ctx, query, values, write):
            self.assertTrue(write)
            if "SET FSTATE='W'" in query and values['month'] == skip:
                return 0
            trace.append((query, dict(values)))
            return 1
        worker._preload_sql = sql
        worker._preload_acl = lambda *a: None
        periods = self.scope['periods'][22]
        worker._preload_closed = lambda *a: periods if closed is None else closed
        worker.Stopwatch = Obj(StartNew=lambda:Obj(ElapsedMilliseconds=9))
        worker._preload_month = op
        worker._preload_worker(self.ctx, self.request, 'task', periods, Obj(IsCancellationRequested=cancelled))
        return trace

    def test_worker_claim_and_stop(self):
        attempts = []
        def ok(ctx, ids, period, phase):
            attempts.append(period)
            return dict(result=str(period), rows=3, traces=14, queries=8)
        trace = self.run_worker(ok, skip=202402)
        self.assertEqual(attempts, [202401, 202403])
        self.assertEqual([v['month'] for q,v in trace if "SET FSTATE='D'" in q], attempts)
        def fail(*a):
            raise ValueError('sensitive detail')
        trace = self.run_worker(fail)
        self.assertEqual(sum("SET FSTATE='E'" in q for q,v in trace), 2)
        self.assertNotIn('sensitive detail', str(trace))
        self.assertEqual(trace[-1][1]['note'], 'check-errors')
        trace = self.run_worker(fail, cancelled=True)
        self.assertEqual(len(trace), 1)
        self.assertEqual(trace[0][1]['note'], 'host-stop')
        attempts.clear()
        self.run_worker(ok, closed=[202401,202403])
        self.assertEqual(attempts,[202401,202403])

    def test_reject_unbounded_or_duplicate_build(self):
        for key, value in [('user',0), ('dc',''), ('periods',{}), ('periods',{22:[202400]}),
                           ('periods',{22:[202401,202401]}), ('periods',{23:[202401]}), ('batch','')]:
            with self.assertRaises(ValueError):
                build.render(self.source, dict(self.scope, **{key:value}))
        code = build.render(self.source, self.scope)
        self.assertEqual(code.count('if _preload_selected(filters):'), 2)
        with self.assertRaises(ValueError):
            build.render(code, self.scope)
        with self.assertRaises(ValueError):
            build.render(self.source + self.source, self.scope)

    def test_recovery_only_for_an_active_worker_and_previous_failure(self):
        self.scope['retry_jobs'] = {22:'job'}
        worker.HttpContext = Obj(Current=object())
        worker.this = Obj(Context=self.ctx)
        worker._base_id = lambda info, data, key: 22 if key == 'FACCTGORGID' else 1
        worker._value = lambda info, data, key: 2024 if 'YEAR' in key.upper() else 3
        worker.FormMetaDataCache = Obj(GetCachedFormMetaData=lambda *a: Obj(BusinessInfo=object()))
        worker._preload_acl = lambda *a: None
        worker._preload_closed = lambda *a: self.scope['periods'][22]
        worker.Stopwatch = Obj(StartNew=lambda:Obj(ElapsedMilliseconds=99))
        self.ctx.Clone = lambda: self.ctx
        queries, months = [], []
        claim = [0]
        def sql(ctx, query, data, write=False):
            queries.append(query)
            self.assertEqual((data['job'],data['uid'],data['org'],data['parent']), ('job',8,22,202403))
            if not write:
                self.assertIn("w.FSTATE='W'", query)
                self.assertIn("e.FSTATE='E'", query)
                return [dict(fmonth='202401')]
            if "SET FSTATE='W'" in query:
                self.assertIn("FNOTE NOT LIKE 'retry-1 %'",query)
                self.assertIn("FNOTE='working'",query)
                return claim[0]
            self.assertIn("FNOTE='retry-1 working'",query)
            return 1
        worker._preload_sql = sql
        worker._preload_month = lambda ctx, ids, p, phases: months.append(p) or dict(result='verified')
        params = Obj(StartRow=1, EndRow=1, FilterParameter=Obj(CustomFilter=object()))
        progress = Obj(result_stats=self.stats)
        worker._preload_recover(params, progress)
        worker.HttpContext.Current = None
        worker._preload_recover(params, Obj(result_stats={}))
        worker._preload_recover(Obj(StartRow=1,EndRow=100), progress)
        self.assertEqual(queries, [])
        worker._preload_recover(params, progress)
        self.assertEqual(len(queries), 2)
        self.assertEqual(months, [])
        claim[0] = 1
        worker._preload_recover(params, progress)
        self.assertEqual(months, [202401])
        self.assertIn("SET FSTATE='D'", queries[-1])

    def test_maintenance_field_is_transient_and_restoration_detects_edits(self):
        with TemporaryDirectory() as temp:
            backup = Path(temp) / 'backup'
            backup.mkdir()
            staged, restored = Path(temp)/'staged', Path(temp)/'restored'
            for name in (REPORT, FILTER):
                doc = export(name)
                update(doc, name, self.source, 'print("previous")')
                ET.ElementTree(doc).write(backup/(name+'.dym'), encoding='utf-16')
            code = build.build(backup, staged, self.source, self.scope)
            fpath = staged/(FILTER+'.dym')
            live = ET.parse(fpath)
            field, = [f for f in live.findall('.//CheckBoxField') if f.findtext('Key') == build.KEY]
            self.assertEqual(field.findtext('.//Value'), 'False')
            build.finish(backup, staged, restored, code, self.source)
            for name in (REPORT, FILTER):
                normal = ET.parse(restored/(name+'.dym'))
                original = ET.parse(backup/(name+'.dym'))
                for label in ('FMAINVERSION','FVERSION'):
                    path = './SQLData/Comment/'+label
                    self.assertGreater(int(normal.findtext(path)),int(ET.parse(staged/(name+'.dym')).findtext(path)))
                    original.find(path).text = normal.findtext(path)
                self.assertEqual(build.structure(original.getroot()),build.structure(normal.getroot()))
            field.find('Name').text = 'changed by someone else'
            live.write(fpath, encoding='utf-16')
            with self.assertRaises(ValueError):
                build.finish(backup,staged,restored,code,self.source)


if __name__ == '__main__':
    main()
