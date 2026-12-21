"""Exercise the deployed read path, including the 2026-01 detail query."""
import ast
import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'report'))
import history_cache
import result_cache


class Progress:
    def __call__(self, message):
        self.events.append(message)

    def __init__(self):
        self.run_timer = SimpleNamespace(Elapsed=SimpleNamespace(TotalSeconds=0))
        self.events = []


def native_methods(names, env):
    tree = ast.parse((ROOT / 'report/result_native.py').read_text())
    methods = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert len(names) == len(methods)
    exec(compile(ast.Module(body=methods, type_ignores=[]), '<archive>', 'exec'), env)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.ids = dict(FACCTGSYSTEMID=1, FACCTGORGID=22, FACCTPOLICYID=1, FCurrencyID=1)
        self.access = [dict(form_id='HS_INOUTSTOCKSUMMARYRPT', requested_orgs=[22], allowed_orgs=[1, 22])]
        self.batch = dict(facctsystemid='1', ffinorgid='22', facctpolicyid='1', fyear='2026', fperiod='1',
                          fid='9', fcomputeid='old', fchckoutdate='2026-02-05', fisacctgforover='1',
                          fisacctging='0', fisseriouserr='0')
        self.old = dict(reference_version='v1', reference_cutoff='date', lcid=2052, roles=['reader'],
                        fields=[], grants=['view'], orgs=['22'], batches=[self.batch],
                        metadata=[dict(fid='stock', fversion='1'), dict(fid='MFDZ_CostRestoreFilter', fversion='1')],
                        cost_runs=[dict(fid='4', fendtime='2026-02-05')])
        self.current = copy.deepcopy(self.old)
        self.current.pop('reference_version')
        self.current.pop('reference_cutoff')
        self.current['metadata'][1]['fversion'] = '2'
        self.snapshot = copy.deepcopy(self.access)
        self.mark = Progress()
        self.latest = 'stored'
        self.queries = []
        self.calls = []
        self.count = 2
        self.finance_errors = []
        self.open = False
        self.read_query = None
        class Host:
            Context = SimpleNamespace(DBId='dc', UserId=7, CurrentOrganizationInfo=SimpleNamespace(ID=22),
                                      UserLocale=SimpleNamespace(LCID=2052))
        self.host = Host()
        self.env = dict(vars(history_cache))
        self.env.update(vars(result_cache))
        self.env.update(this=self.host, _history_decode=json.loads, _history_json=json.dumps,
                        _history_sql=self.sql, _text=str, _result_columns=lambda: ['FPERIOD', 'FINTOTAL'],
                        _result_invalid_financial_sql=lambda: '(invalid)', _result_checkpoint=self.check,
                        _result_access_snapshot=lambda entries: self.snapshot,
                        _result_replay=lambda *a: self.calls.append('replayed') or True,
                        _reference_saved_frames=lambda *a: [], _origin_audit_tables={}, _result_build_states={},
                        _result_append_trace=lambda *a: None, _result_error=lambda e: self.fail(str(e)),
                        Guid=SimpleNamespace(NewGuid=lambda: SimpleNamespace(ToString=lambda: 'new')),
                        Stopwatch=SimpleNamespace(StartNew=lambda: self.mark.run_timer))
        native_methods(['_result_try_read', '_result_read_candidate', '_result_save_checkpoint'], self.env)

    def sql(self, query, values=None, write=False):
        self.queries.append(query)
        if query.startswith('UPDATE dbo.MFDZ_CR_ResultSet'):
            self.upgrade = values
        if query.startswith('SELECT 1 ok WHERE'):
            return [dict(ok='1')]
        if query.startswith('SELECT TOP 1 FID,'):
            self.read_query = values
            return [dict(fid='stored', fcheckpoint=json.dumps(self.old), faccess=json.dumps(self.access),
                         frowcount='2', ftracecount='3', fquerycount='115', fsavedutc='2026-10-26')]
        if query.startswith('SELECT TOP 1 FID FROM'):
            self.assertEqual(values, self.read_query)
            return [dict(fid=self.latest)]
        if query.startswith('SELECT FMONTH'):
            return [dict(fmonth='202601', frequired='1', frows='2', ftraces='3')]
        if query.startswith('SELECT (SELECT COUNT'):
            return [dict(frows=str(self.count), ftraces='3', fqueries='115')]
        if '(invalid)' in query:
            return self.finance_errors
        return []

    def check(self, last, progress, previous=None, archive=False):
        self.calls.append('archive' if archive else 'live')
        self.assertEqual(last, 202601)
        return self.current if archive else self.old

    def read(self, summary=False, filters=None):
        return self.env['_result_try_read']('private', self.ids, 202601, 202601, [202601], filters or {},
                                            0, summary, self.mark, [202601] if self.open else [])

    def test_direct_read_does_not_reopen_source_queries(self):
        self.assertTrue(self.read())
        self.assertEqual(self.calls, ['archive'])
        self.assertEqual(self.mark.result_stats['validated_queries'], 0)
        self.assertEqual(self.mark.result_stats['archived_utc'], '2026-10-26')
        self.assertTrue(self.mark.result_stats['archive_hit'])
        self.assertTrue(any('FROM dbo.MFDZ_CR_ResultTrace' in q and 'INTO [private_ORIGIN]' in q for q in self.queries))
        self.assertFalse(any('FXMLOUTPUT' in q or 'UPDATE dbo.' in q for q in self.queries))
        self.assertEqual(self.env['_origin_audit_tables'][self.host], 'private_ORIGIN')

    def test_checks_all_scope_axes_for_lookup_and_concurrent_read(self):
        self.assertTrue(self.read(True, {'FSTOCKId': (object(), 29)}))
        scope = json.loads(self.read_query['request'])
        self.assertEqual(scope['filters'], {'fstockid': '29'})
        self.assertTrue(scope['annual_summary'])
        self.assertEqual(scope['ids'], history_cache.history_plain(self.ids))
        self.assertEqual((scope['user'], scope['dc'], scope['currentorg'], scope['first'], scope['last']),
                         (7, 'dc', 22, 202601, 202601))
        lookups = [q for q in self.queries if q.startswith('SELECT TOP 1 FID')]
        self.assertEqual(len(lookups), 2)
        for query in lookups:
            for match in ("FSTATE='R'", 'FUSERID=@user', 'FDATA_CENTER=@dc', 'FCURRENTORG=@currentorg',
                          'FORGID=@org', 'FFIRSTPERIOD=@first', 'FLASTPERIOD=@last', 'FFORMAT=@format',
                          'CONVERT(varbinary(max),FREQUEST)', 'ORDER BY FCOMPLETEDUTC DESC'):
                self.assertIn(match, query)

    def test_unclosed_period_retains_full_validation(self):
        self.open = True
        self.assertTrue(self.read())
        self.assertEqual(self.calls, ['live', 'live', 'replayed'])
        self.assertNotIn('archive_hit', self.mark.result_stats)

    def test_missing_or_untrusted_batches_are_ineligible(self):
        eligible = result_cache.result_archive_eligible
        self.assertTrue(eligible(self.old, self.access, self.ids, [202601]))
        for field, value in [('fcomputeid', ''), ('fchckoutdate', ''), ('fisacctging', '1'), ('fisseriouserr', '1'),
                             ('fisacctgforover', '0'), ('ffinorgid', '1'), ('facctpolicyid', '4'), ('facctsystemid', '7')]:
            old = dict(self.old, batches=[dict(self.batch, **{field: value})])
            self.assertFalse(eligible(old, self.access, self.ids, [202601]), field)
        self.assertFalse(eligible(self.old, [], self.ids, [202601]))
        self.assertFalse(eligible(self.old, [dict(self.access[0], allowed_orgs=[])], self.ids, [202601]))
        self.assertFalse(eligible(self.old, self.access, self.ids, [202601, 202602]))
        self.assertFalse(eligible(dict(self.old, batches=[self.batch]*2), self.access, self.ids, [202601]))

    def test_closed_report_rejects_permissions_models_and_run_changes(self):
        for field, value in [('roles', []), ('fields', ['no-cost']), ('grants', []), ('orgs', []),
                             ('cost_runs', [dict(fid='5')]), ('batches', [dict(self.batch, fcomputeid='new')]),
                             ('batches', [dict(self.batch, fchckoutdate='')]), ('metadata', [dict(fid='stock', fversion='2')])]:
            self.assertFalse(result_cache.result_archive_same(self.old, dict(self.current, **{field: value})), field)
        self.assertFalse(result_cache.result_archive_same(self.old, None))

    def test_background_and_interactive_timestamps(self):
        iso = '2024-02-29 08:07:06'
        worker = '2024/2/29 8:07:06'
        for section, key in [('batches', 'fchckoutdate'), ('cost_runs', 'fendtime'),
                             ('currencies', 'fmodifydate'), ('organizations', 'fmodifydate')]:
            self.old.setdefault(section, [{}])[0][key] = iso
            self.current.setdefault(section, [{}])[0][key] = worker
        baseline = copy.deepcopy(self.old)
        self.assertTrue(self.read())
        self.assertEqual(self.calls, ['archive'])
        self.assertTrue(result_cache.result_archive_same(self.current, self.old))
        self.assertEqual(self.old, baseline)
        for changed in ['2024/2/29 8:07:07', '2024/2/29 8:07:06.001', '2024/2/29 8:07:06Z', '',
                        '02/29/2024 08:07:06', '2024/2/28 8:07:06', '2024/2/29 8:07:06 ']:
            other = copy.deepcopy(self.current)
            other['batches'][0]['fchckoutdate'] = changed
            self.assertFalse(result_cache.result_archive_same(self.old, other))
        for other in ['2023/2/29 0:00:00', '2024/1/32 0:00:00', '2024/1/1 24:00:00', '2024/1/1 0:60:00']:
            self.assertEqual(result_cache._archive_timestamp(other), other)
        self.assertFalse(result_cache.result_archive_same(self.old, dict(self.current, roles=[])))
        self.old['organizations'][0]['fname'] = iso
        self.current['organizations'][0]['fname'] = worker
        self.assertFalse(result_cache.result_archive_same(self.old, self.current))

    def test_legacy_checkpoint_still_scopes_grants(self):
        old = dict(self.old, grants=[dict(fobjecttypeid='stock', view='yes'), dict(fobjecttypeid='irrelevant')])
        current = dict(self.current, dependency_scope=dict(metadata=['stock','mfdz_costrestorefilter'], permissions=['stock']),
                       grants=old['grants'][:1])
        self.assertTrue(result_cache.result_archive_same(old, current))
        current['grants'] = []
        self.assertFalse(result_cache.result_archive_same(old, current))

    def test_compaction_keeps_the_original_reference_and_rechecks_the_scope(self):
        self.old['grants'] = [dict(fobjecttypeid='stock', view='yes'), dict(fobjecttypeid='other')]
        self.old['metadata'].append(dict(fid='other', fversion='8'))
        self.current.update(dependency_scope=dict(metadata=['stock','mfdz_costrestorefilter'],permissions=['stock']),
                            grants=self.old['grants'][:1])
        self.assertTrue(self.read())
        self.assertEqual(self.upgrade['id'], 'stored')
        self.assertEqual(json.loads(self.upgrade['prior']), self.old)
        compact = json.loads(self.upgrade['checkpoint'])
        self.assertEqual(compact['metadata'], self.old['metadata'][:2])
        self.assertEqual(compact['grants'], self.old['grants'][:1])
        self.assertEqual(compact['reference_version'], self.old['reference_version'])
        self.assertEqual(compact['reference_cutoff'], self.old['reference_cutoff'])
        self.assertTrue(result_cache.result_archive_same(compact, self.current))
        self.assertFalse(result_cache.result_archive_same(compact, dict(self.current, grants=[])))

    def assert_rejected(self):
        self.assertFalse(self.read())
        self.assertNotIn(self.host, self.env['_origin_audit_tables'])
        self.assertIn('DROP TABLE [private]', self.queries)
        self.assertIn('DROP TABLE [private_ORIGIN]', self.queries)
        self.assertFalse(self.mark.result_stats['hit'])

    def test_organization_revocation_after_copy_cleans_private_tables(self):
        self.snapshot = None
        self.assert_rejected()

    def change_extension(self):
        scope = dict(forms=['stock', 'bd_material', 'mfdz_costrestorefilter'],
                     permissions=['stock', 'bd_material'],
                     metadata=['stock', 'bd_material', 'mfdz_costrestorefilter', 'material-extension'])
        for record, version in [(self.old, '11'), (self.current, '12')]:
            record['dependency_scope'] = copy.deepcopy(scope)
            record['metadata'].extend([dict(fid='BD_MATERIAL', fversion='7', fmainversion=version),
                                       dict(fid='material-extension', fversion=version, fmainversion=version)])
        def validate(identity, progress, prepare, fresh):
            self.assertEqual((identity, prepare, fresh), ('stored', False, True))
            self.calls.append('fresh')
            progress.result_stats['validated_queries'] = 115
            return True
        self.env['_result_replay'] = validate

    def test_inherited_edit_validates_once_then_reads_directly(self):
        self.change_extension()
        self.mark.result_dependency_scope = self.old['dependency_scope']
        self.assertTrue(self.read())
        self.assertEqual(self.calls, ['archive', 'fresh', 'archive'])
        self.assertTrue(self.mark.result_stats['archive_revalidated'])
        self.assertEqual(self.mark.result_stats['validated_queries'], 115)
        self.assertFalse(hasattr(self.mark, 'result_dependency_scope'))
        self.assertEqual(json.loads(self.upgrade['prior']), self.old)
        self.old = json.loads(self.upgrade['checkpoint'])
        self.assertEqual(self.old['reference_version'], 'v1')
        self.assertEqual(self.old['reference_cutoff'], 'date')
        self.calls.clear()
        self.assertTrue(self.read())
        self.assertEqual(self.calls, ['archive'])
        self.assertEqual(self.mark.result_stats['validated_queries'], 0)

    def test_inherited_edit_never_exempts_a_changed_dependency_or_permission(self):
        self.change_extension()
        def denied(current, accesses=None):
            self.assertFalse(result_cache.result_archive_extension_change(self.old, current, accesses or self.access))
        for field in ('grants', 'roles', 'orgs', 'batches', 'cost_runs'):
            denied(dict(self.current, **{field: []}))
        denied(dict(self.current, fields=['private']))
        denied(self.current, self.access + [dict(form_id='material-extension')])
        denied(dict(self.current, metadata=self.current['metadata'][:-1]))
        denied(dict(self.current, metadata=self.current['metadata'] + [dict(fid='new')]))
        denied(dict(self.current, dependency_scope=None))
        for index, key in [(0, 'fmainversion'), (2, 'fversion'), (2, 'fmainversion'), (3, 'fversion')]:
            changed = copy.deepcopy(self.current)
            changed['metadata'][index][key] = '13'
            denied(changed)
        self.snapshot = None
        self.assert_rejected()
        self.assertNotIn('fresh', self.calls)

    def test_failed_or_incomplete_revalidation_keeps_original_archive(self):
        self.change_extension()
        for value in (False, True):
            self.env['_result_replay'] = lambda *a: value
            self.assert_rejected()
            self.assertFalse(hasattr(self, 'upgrade'))

    def test_revalidation_rechecks_both_model_and_access_changes(self):
        self.change_extension()
        def check(last, progress, previous=None, archive=False):
            if not archive:
                return self.old
            return self.current if previous else dict(self.current, fields=['new'])
        self.env['_result_checkpoint'] = check
        self.assert_rejected()
        self.assertFalse(hasattr(self, 'upgrade'))
        self.env['_result_checkpoint'] = self.check
        snapshots = iter([self.access, None])
        self.env['_result_access_snapshot'] = lambda entries: next(snapshots)
        self.assert_rejected()
        self.assertFalse(hasattr(self, 'upgrade'))

    def test_model_recheck_cannot_use_a_saved_sql_plan(self):
        record = dict(fqseq='0', frequest='{"kind":"unknown","query":{}}')
        class GenericList:
            def __getitem__(self, key):
                return list
        self.env.update(_ledger_replay=lambda *a: self.fail('old native plan was called'),
                        _history_sql=lambda *a: [record], List=GenericList(), SqlParam=object)
        native_methods(['_result_replay'], self.env)
        self.assertFalse(self.env['_result_replay']('stored', self.mark, False, True))

    def test_running_cost_or_dynamic_rules_reject_after_copy(self):
        self.current = None
        self.assert_rejected()

    def test_concurrent_publication_is_not_hidden(self):
        self.latest = 'new'
        self.assert_rejected()

    def test_incomplete_copy_or_financial_mismatch_never_reaches_user(self):
        self.count = 1
        self.assertFalse(self.read())
        self.count = 2
        self.finance_errors = [dict(bad=1)]
        self.assertFalse(self.read())
        self.assertFalse(any('INTO [private]' in q for q in self.queries))

    def test_forced_refresh_bypasses_result_and_source_reads(self):
        self.mark.refresh_history = True
        self.assertFalse(self.read())
        self.assertIsNone(self.read_query)
        self.assertEqual(self.env['_result_build_states'][self.host]['id'], 'new')
        self.assertFalse(any('DELETE ' in q for q in self.queries))
        writes = []
        store = SimpleNamespace(get=lambda *a: self.fail('reused old result'), put=lambda *a: writes.append(a))
        data = history_cache.history_cached_source(store, 'scope', lambda: 'same', lambda: ['new'], refresh=True)
        self.assertEqual(data, ['new'])
        self.assertEqual(writes, [('scope', 'same', ['new'])])
        versions = iter(['before', 'after'])
        history_cache.history_cached_source(store, 'scope', lambda: next(versions), lambda: ['partial'], refresh=True)
        self.assertEqual(len(writes), 1)


if __name__ == '__main__':
    unittest.main()
