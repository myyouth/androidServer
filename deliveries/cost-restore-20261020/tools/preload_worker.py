# -*- coding: utf-8 -*-
"""Temporary, opt-in monthly backfill for an authenticated BOS report instance.

Appended only to the maintenance release. The build supplies an explicit
data center, user, allowed current orgs, policy, currency and a period list.
Never alter a context's organization, role, user or data permission filters.
"""
import sys

_PRELOAD_FIELD = 'F_MFDZ_PreloadMonths'
_PRELOAD_TARGET = 'MFDZ_CostRestoreRpt'
_PRELOAD_COLUMNS = [('FPERIOD', u'期间', 110), ('FORGNUMBER', u'核算组织', 110),
                    ('FTASKSTATE', u'单月存档状态', 155), ('FTASKROWS', u'明细行数', 100),
                    ('FTASKTRACES', u'追溯条数', 100), ('FTASKNOTE', u'后台任务说明', 510)]


def _preload_selected(filters):
    if filters is None or getattr(filters, 'FilterParameter', None) is None:
        return False
    custom = filters.FilterParameter.CustomFilter
    if custom is None:
        return False
    info = FormMetaDataCache.GetCachedFormMetaData(this.Context, 'MFDZ_CostRestoreFilter').BusinessInfo
    return bool(_value(info, custom, _PRELOAD_FIELD))


def _preload_headers():
    header = ReportHeader()
    for i, item in enumerate(_PRELOAD_COLUMNS):
        key, name, width = item
        col = header.AddChild(key, LocaleValue(name, this.Context.UserLocale.LCID))
        col.ColIndex, col.Width = i, width
    return header


def _preload_sql(ctx, statement, values, write=False):
    params = List[SqlParam]()
    for key, value in values.items():
        params.Add(SqlParam('@' + key, KDDbType.String, _text(value)))
    if write:
        return DBUtils.Execute(ctx, '/*dialect*/ ' + statement, params)
    data = DBUtils.ExecuteDataSet(ctx, '/*dialect*/ ' + statement, params)
    try:
        return [dict((col.ColumnName.lower(), '' if Convert.IsDBNull(r[col]) else _text(r[col]))
                     for col in data.Tables[0].Columns) for r in data.Tables[0].Rows]
    finally:
        data.Dispose()


def _preload_validate_context(ctx, scope, org):
    if (_text(ctx.DBId) != scope['dc'] or int(ctx.UserId) != scope['user'] or
            int(ctx.CurrentOrganizationInfo.ID) != org or org not in scope['periods'] or
            int(ctx.UserLocale.LCID) != scope['lcid']):
        raise ValueError(u'请使用预存任务指定的数据中心、登录账号和当前核算组织。')


def _preload_acl(ctx, org):
    for key in (_PRELOAD_TARGET, STOCK_REPORT, COST_REPORT):
        form = FormMetaDataCache.GetCachedFormMetaData(ctx, key).BusinessInfo.GetForm()
        obj = BusinessObject()
        obj.Id, obj.PermissionControl, obj.PermissionObjectID = key, 1, form.PermissionObjectId
        allowed = PermissionServiceHelper.GetPermissionOrg(ctx, obj, '6e44119a58cb4a8e86f6c385e14a17ad')
        if org not in [int(item) for item in allowed]:
            raise ValueError(u'当前组织没有报表查看权限 ' + key)
        limits = PermissionServiceHelper.GetBaseDataTempTable(ctx, key)
        if limits is not None and limits.Count:
            raise ValueError(u'当前权限不支持预存 ' + key)


def _preload_closed(ctx, scope, org):
    rows = _preload_sql(ctx, '''SELECT a.FYEAR*100+a.FPERIOD FMONTH,a.FCOMPUTEID,a.FISACCTGFOROVER,
a.FISACCTGING,a.FISSERIOUSERR FROM T_HS_OUTACCTG a
JOIN T_HS_CALDIMENSIONS d ON a.FDIMENSIONID=d.FDIMENSIONID
WHERE d.FACCTSYSTEMID=@sys AND d.FACCTPOLICYID=@policy AND d.FFINORGID=@org
AND a.FCHCKOUTDATE IS NOT NULL ORDER BY a.FYEAR,a.FPERIOD''',
                        dict(sys=scope['system'], policy=scope['policy'], org=org))
    closed = []
    for row in rows:
        p = result_period(row['fmonth'])
        if not p or p in closed:
            raise ValueError(u'核算期间不唯一。')
        if (row['fisacctgforover'] == '1' and row['fisacctging'] == '0' and
                row['fisseriouserr'] == '0' and row['fcomputeid'].strip()):
            closed.append(p)
    return closed


def _preload_request(ctx, ids, period):
    report = FormMetaDataCache.GetCachedFormMetaData(ctx, _PRELOAD_TARGET)
    form = report.BusinessInfo.GetForm()
    if _text(form.FilterObject).lower() != 'mfdz_costrestorefilter':
        raise ValueError(u'报表过滤对象已变化。')
    info = FormMetaDataCache.GetCachedFormMetaData(ctx, form.FilterObject).BusinessInfo
    custom = DynamicObject(info.GetDynamicObjectType())
    for key, identity in ids.items():
        field = info.GetField(key)
        value = BusinessDataServiceHelper.LoadSingle(ctx, Convert.ToInt64(identity), field.RefFormDynamicObjectType)
        if value is None:
            raise ValueError(u'无法读取本组织核算维度。')
        field.DynamicProperty.SetValue(custom, value)
        field.RefIDDynamicProperty.SetValue(custom, Convert.ToInt64(identity))
    for key in ('FYear', 'FENDYEAR'):
        _set(info, custom, key, str(period // 100))
    for key in ('FPeriod', 'FEndPeriod'):
        _set(info, custom, key, str(period % 100))
    for key in ('F_MFDZ_IncludeOpenPeriod', 'F_MFDZ_AnnualSummary', 'F_MFDZ_RefreshHistory', _PRELOAD_FIELD):
        _set(info, custom, key, False)
    rp = RptParams()
    rp.FormId = form.FilterObject
    rp.StartRow, rp.EndRow, rp.IsRefresh = 1, 1, False
    rp.FilterParameter = FilterParameter()
    rp.FilterParameter.CustomFilter = custom
    rp.FilterParameter.IsolationOrgList.Add(Convert.ToInt64(ids['FACCTGORGID']))
    rp.FilterFieldInfo = FilterFieldInfo()
    rp.CustomParams.Add('OpenParameter', '')
    rp.BaseDataTempTable.AddRange(PermissionServiceHelper.GetBaseDataTempTable(ctx, _PRELOAD_TARGET))
    if form.ParameterObjectId:
        pm = FormMetaDataCache.GetCachedFormMetaData(ctx, form.ParameterObjectId)
        rp.ParameterData = DynamicObject(pm.BusinessInfo.GetDynamicObjectType())
    return ReportServiceParameter(ctx, report.BusinessInfo, Guid.NewGuid().ToString(), rp)


def _preload_proof(stats, counts, period, expected, snapshot):
    if (not stats.get('archive_hit') or not stats.get('hit') or stats.get('validated_queries') != 0
            or stats.get('replay_mode') != 'closed-period-archive' or not stats.get('set_id')
            or not snapshot or snapshot.get('fstate') != 'R' or not snapshot.get('fcompletedutc')
            or snapshot['fid'].lower() != stats['set_id'].lower()
            or snapshot['frequest'] != expected or int(snapshot['fmonth']) != period
            or int(snapshot['frowcount']) != int(counts) or int(stats['rows']) != int(counts)
            or int(snapshot['ftracecount']) != int(stats['cached_trace_rows'])):
        raise ValueError(u'未确认单月存档直接读取。')
    return dict(result=stats['set_id'], rows=counts, traces=stats['cached_trace_rows'],
                queries=snapshot['fquerycount'])


def _preload_month(ctx, ids, period, phase):
    # Independent BOS report instances, one month each. All financial math,
    # org isolation, native permissions and atomic publication stay unchanged.
    org = int(ids['FACCTGORGID'])
    expected = _history_json(dict(format=RESULT_FORMAT, dc=_text(ctx.DBId), user=ctx.UserId,
                                  currentorg=ctx.CurrentOrganizationInfo.ID, ids=history_plain(ids),
                                  first=period, last=period, filters={}, category=Convert.ToInt64(0),
                                  locale=ctx.UserLocale.LCID))
    for attempt in range(2):
        phase[0] = 'prepare'
        request = _preload_request(ctx, ids, period)
        page = None
        try:
            phase[0] = 'report'
            if _has_report_data_service():
                response = SysReportServiceHelper.GetReportData(request)
                page = response.DataSource
                table = _text(page.TableName)
            else:
                table = _text(SysReportServiceHelper.GetDataTableName(request))
            if not Regex.IsMatch(table, r'\A#?[A-Za-z_][A-Za-z0-9_]*\z'):
                raise ValueError(u'无法识别报表临时结果。')
            phase[0] = 'evidence'
            proof = _preload_sql(ctx, 'SELECT TOP 1 FTRACE FROM [' + table +
                                 "_ORIGIN] WHERE FTYPE='result-cache' ORDER BY FSEQ DESC", {})
            if not proof:
                raise ValueError(u'缺少预存结果标识。')
            stats = _history_decode(proof[0]['ftrace'])
            if not stats.get('archive_hit') or stats.get('validated_queries') != 0:
                if attempt or not (stats.get('saved_months') == 1 or stats.get('archive_revalidated')):
                    phase[0] = 'not-ready-' + '-'.join(key for key in ('archive_rejected','error','not_saved','save_error','bypass','invalidated') if stats.get(key))
                    raise ValueError(_text(stats.get('not_saved') or stats.get('save_error') or
                                           stats.get('bypass') or stats.get('error') or u'未生成可直接读取的存档。'))
                continue
            phase[0] = 'verify'
            actual = _preload_sql(ctx, 'SELECT COUNT(*) N FROM [' + table + ']', {})[0]['n']
            found = _preload_sql(ctx, '''SELECT TOP 1 r.FID,r.FSTATE,r.FCOMPLETEDUTC,r.FREQUEST,
r.FROWCOUNT,r.FTRACECOUNT,r.FQUERYCOUNT,m.FMONTH FROM dbo.MFDZ_CR_ResultSet r
JOIN dbo.MFDZ_CR_ResultMonth m ON m.FSETID=r.FID AND m.FREQUIRED=1 AND m.FMONTH=@month
WHERE r.FDATA_CENTER=@dc AND r.FUSERID=@uid AND r.FCURRENTORG=@org AND r.FORGID=@org
AND r.FFIRSTPERIOD=@month AND r.FLASTPERIOD=@month AND r.FSTATE='R' AND r.FFORMAT=@fmt
AND CONVERT(varbinary(max),r.FREQUEST)=CONVERT(varbinary(max),CONVERT(nvarchar(max),@spec))
ORDER BY r.FCOMPLETEDUTC DESC,r.FID''', dict(month=period, dc=ctx.DBId, uid=ctx.UserId,
                                           org=org, fmt=RESULT_FORMAT, spec=expected))
            phase[0] = 'match' if found else 'no-exact-request'
            return _preload_proof(stats, actual, period, expected, found[0] if found else None)
        finally:
            try:
                if page is not None:
                    page.Dispose()
            finally:
                SysReportServiceHelper.CloseReportInstance(request)
    raise ValueError(u'预存后直读复核失败。')


def _preload_note(exc, phase):
    # Store phase and call sites only. No session, SQL, or form data in the log.
    frames = []
    tb = sys.exc_info()[2]
    while tb is not None:
        frames.append(tb.tb_frame.f_code.co_name + '-' + str(tb.tb_lineno))
        tb = tb.tb_next
    return (phase + ' ' + type(exc).__name__ + ' ' + ' '.join(frames[-4:]))[:180]


def _preload_diagnostic(error, phase):
    # Classify a propagated exception without logging query text, invoices,
    # material names or session data. Only the plugin's call sites are retained.
    message = _text(error)
    group = type(error).__name__
    for pattern, kind in ((u'超时|[Tt]imeout', 'timeout'), (u'死锁|deadlock', 'deadlock'),
                          (u'退货单成本', 'return-cost'), (u'权限|不可见', 'access'),
                          (u'拆卸依赖', 'disassembly'), ('Duplicate inventory', 'duplicates'),
                          ('Transfer cost differs', 'transfer-cost'), ('Negative', 'reversal'),
                          ('Multiple source links', 'links'), ('dependency cycle', 'cycle')):
        if Regex.IsMatch(message, pattern):
            group = kind
            break
    parts = [item.Value for item in Regex.Matches(message, r'[A-Za-z_][A-Za-z_0-9]{1,48}:[0-9]{1,5}(?=,|\])')]
    return (phase + ' ' + group + ' ' + ','.join(parts[-4:]))[:200]


def _preload_recover(filters, progress):
    # Maintenance only: retry a previous failed month *between* the authenticated
    # worker's one-row probes. No interactive query starts recovery. An atomic
    # claim permits one attempt per failure, without restarting the parent job.
    try:
        if (HttpContext.Current is not None or
                not getattr(progress, 'result_stats', {}).get('archive_hit') or
                getattr(filters, 'EndRow', None) != 1 or getattr(filters, 'StartRow', None) != 1):
            return
        ctx, scope = this.Context, _PRELOAD_SCOPE
        org = int(ctx.CurrentOrganizationInfo.ID)
        job = scope.get('retry_jobs', {}).get(org)
        if not job:
            return
        _preload_validate_context(ctx, scope, org)
        info = FormMetaDataCache.GetCachedFormMetaData(ctx, 'MFDZ_CostRestoreFilter').BusinessInfo
        custom = filters.FilterParameter.CustomFilter
        ids = dict((key, _base_id(info, custom, key)) for key in
                   ('FACCTGSYSTEMID','FACCTGORGID','FACCTPOLICYID','FCurrencyID'))
        first = int(_value(info, custom, 'FYear')) * 100 + int(_value(info, custom, 'FPeriod'))
        last = int(_value(info, custom, 'FENDYEAR')) * 100 + int(_value(info, custom, 'FEndPeriod'))
        if (first != last or first not in scope['periods'][org] or int(ids['FACCTGORGID']) != org
                or int(ids['FACCTGSYSTEMID']) != scope['system'] or int(ids['FACCTPOLICYID']) != scope['policy']
                or int(ids['FCurrencyID']) != scope['currency']):
            return
        values = dict(dc=ctx.DBId, uid=ctx.UserId, job=job, org=org, parent=first)
        candidates = _preload_sql(ctx, """SELECT TOP 1 e.FMONTH FROM dbo.MFDZ_CR_Preload e
JOIN dbo.MFDZ_CR_Preload w ON w.FJOB=e.FJOB AND w.FORGID=e.FORGID
AND w.FUSERID=e.FUSERID AND w.FDC=e.FDC
WHERE e.FDC=@dc AND e.FORGID=@org AND e.FUSERID=@uid AND e.FJOB=@job
AND w.FMONTH=@parent AND w.FSTATE='W' AND w.FNOTE='working'
AND e.FSTATE='E' AND e.FNOTE NOT LIKE 'retry-1 %' ORDER BY e.FMONTH""", values)
        if not candidates:
            return
        month = int(candidates[0]['fmonth'])
        if month == first or month not in scope['periods'][org]:
            return
        _preload_acl(ctx, org)
        if month not in _preload_closed(ctx, scope, org):
            return
        values['month'] = month
        where = """ WHERE FDC=@dc AND FUSERID=@uid AND FORGID=@org AND FJOB=@job AND FMONTH=@month"""
        claimed = _preload_sql(ctx, """UPDATE dbo.MFDZ_CR_Preload SET FSTATE='W',FNOTE=N'retry-1 working',
FBEGUN=SYSUTCDATETIME(),FENDED=NULL""" + where + """ AND FSTATE='E' AND FNOTE NOT LIKE 'retry-1 %'
AND EXISTS(SELECT 1 FROM dbo.MFDZ_CR_Preload WHERE FJOB=@job AND FMONTH=@parent
AND FSTATE='W' AND FNOTE='working')""", values, True)
        if int(claimed) != 1:
            return
        phase = ['start']
        where += " AND FSTATE='W' AND FNOTE='retry-1 working'"
        try:
            timer = Stopwatch.StartNew()
            worker = ctx.Clone()
            _preload_validate_context(worker, scope, org)
            proof = _preload_month(worker, ids, month, phase)
            values.update(proof)
            values['millis'] = timer.ElapsedMilliseconds
            _preload_sql(ctx, """UPDATE dbo.MFDZ_CR_Preload SET FSTATE='D',FENDED=SYSUTCDATETIME(),
FRESULTID=@result,FROWS=@rows,FTRACES=@traces,FQUERIES=@queries,FMILLIS=@millis,
FNOTE=N'archive-hit, replay=0'""" + where, values, True)
        except Exception as error:
            values['note'] = 'retry-1 ' + _preload_diagnostic(error, phase[0])
            _preload_sql(ctx, """UPDATE dbo.MFDZ_CR_Preload SET FSTATE='E',FENDED=SYSUTCDATETIME(),
FNOTE=@note""" + where, values, True)
    except Exception:
        # A recovery failure must not invalidate the parent's verified result.
        return


def _preload_worker(ctx, ids, job, periods, cancel):
    org = int(ids['FACCTGORGID'])
    phase, failures = ['start'], 0
    pending_note = 'interrupted'
    try:
        for period in periods:
            if cancel.IsCancellationRequested or failures >= 2:
                pending_note = 'host-stop' if cancel.IsCancellationRequested else 'check-errors'
                break
            values = dict(job=job, month=period)
            claimed = _preload_sql(ctx, """UPDATE dbo.MFDZ_CR_Preload SET FSTATE='W',FBEGUN=SYSUTCDATETIME(),FNOTE=N'working'
WHERE FJOB=@job AND FMONTH=@month AND FSTATE='Q'""", values, True)
            if int(claimed) != 1:
                continue
            try:
                phase[0] = 'scope'
                _preload_validate_context(ctx, _PRELOAD_SCOPE, org)
                _preload_acl(ctx, org)
                if period not in _preload_closed(ctx, _PRELOAD_SCOPE, org):
                    raise ValueError(u'核算期间已变更。')
                timer = Stopwatch.StartNew()
                proof = _preload_month(ctx, ids, period, phase)
                values.update(proof)
                values['millis'] = timer.ElapsedMilliseconds
                phase[0] = 'commit'
                _preload_sql(ctx, """UPDATE dbo.MFDZ_CR_Preload SET FSTATE='D',FENDED=SYSUTCDATETIME(),FRESULTID=@result,
FROWS=@rows,FTRACES=@traces,FQUERIES=@queries,FMILLIS=@millis,FNOTE=N'archive-hit, replay=0'
WHERE FJOB=@job AND FMONTH=@month AND FSTATE='W'""", values, True)
                failures = 0
            except Exception as error:
                failures += 1
                _preload_sql(ctx, """UPDATE dbo.MFDZ_CR_Preload SET FSTATE='E',FENDED=SYSUTCDATETIME(),FNOTE=@note
WHERE FJOB=@job AND FMONTH=@month AND FSTATE='W'""", dict(job=job, month=period, note=_preload_note(error, phase[0])), True)
    except Exception as error:
        pending_note = _preload_note(error, phase[0])
    finally:
        try:
            _preload_sql(ctx, """UPDATE dbo.MFDZ_CR_Preload SET FSTATE='S',FENDED=SYSUTCDATETIME(),FNOTE=@note
WHERE FJOB=@job AND FSTATE IN ('Q','W')""", dict(job=job,note=pending_note), True)
        except Exception:
            pass


def _preload_run(ctx, ids, job, periods, cancel, culture):
    from System.Threading import Thread
    thread = Thread.CurrentThread
    saved = thread.CurrentCulture
    try:
        thread.CurrentCulture = culture
        _preload_worker(ctx, ids, job, periods, cancel)
    finally:
        thread.CurrentCulture = saved


def _preload_begin(ctx, ids, scope):
    from System import Action
    from System.Threading import CancellationToken, Thread
    from System.Web.Hosting import HostingEnvironment
    org = int(ids['FACCTGORGID'])
    _preload_validate_context(ctx, scope, org)
    _preload_acl(ctx, org)
    periods = list(scope['periods'][org])
    if not periods or sorted(periods) != _preload_closed(ctx, scope, org):
        raise ValueError(u'结账清单已变更，请先核对。')
    task = Guid.NewGuid().ToString()
    values = dict(uid=ctx.UserId, org=org, job=task, dc=ctx.DBId, batch=scope['batch'])
    # Serialize launches in a short transaction. No lock during computation.
    rows = _preload_sql(ctx, """SET XACT_ABORT ON;
IF OBJECT_ID('dbo.MFDZ_CR_Preload','U') IS NULL
CREATE TABLE dbo.MFDZ_CR_Preload(
FJOB uniqueidentifier NOT NULL,FDC nvarchar(64) NOT NULL,FUSERID bigint NOT NULL,FORGID bigint NOT NULL,
FBATCH nvarchar(64) NOT NULL,FMONTH int NOT NULL,FSTATE char(1) NOT NULL,FRESULTID uniqueidentifier NULL,
FROWS int NULL,FTRACES int NULL,FQUERIES int NULL,FMILLIS bigint NULL,FNOTE nvarchar(240) NULL,
FCREATED datetime2 NOT NULL DEFAULT SYSUTCDATETIME(),FBEGUN datetime2 NULL,FENDED datetime2 NULL,
CONSTRAINT PK_MFDZ_CR_Preload PRIMARY KEY(FJOB,FMONTH));
BEGIN TRY BEGIN TRAN;
IF NOT EXISTS(SELECT 1 FROM dbo.MFDZ_CR_Preload WITH(TABLOCKX,HOLDLOCK)
WHERE FDC=@dc AND FUSERID=@uid AND FORGID=@org AND (FBATCH=@batch OR FSTATE IN ('Q','W')))
BEGIN
 INSERT dbo.MFDZ_CR_Preload(FJOB,FDC,FUSERID,FORGID,FBATCH,FMONTH,FSTATE)
 SELECT @job,@dc,@uid,@org,@batch,p.FMONTH,'Q' FROM (VALUES """ +
                         ','.join('(' + str(int(p)) + ')' for p in periods) + """)p(FMONTH);
END;
COMMIT;END TRY BEGIN CATCH IF XACT_STATE()<>0 ROLLBACK;THROW;END CATCH;
SELECT TOP 1 FJOB FROM dbo.MFDZ_CR_Preload WHERE FDC=@dc AND FUSERID=@uid AND FORGID=@org
ORDER BY FCREATED DESC,FJOB""", values)
    if not rows:
        raise ValueError(u'任务未保存。')
    task_id = rows[0]['fjob']
    if task_id.lower() == task.lower():
        try:
            worker_ctx = ctx.Clone()
            _preload_validate_context(worker_ctx, scope, org)
            culture = Thread.CurrentThread.CurrentCulture.Clone()
            run = Action[CancellationToken](lambda token: _preload_run(worker_ctx, ids, task, periods, token, culture))
            HostingEnvironment.QueueBackgroundWorkItem(run)
        except Exception:
            _preload_sql(ctx, """UPDATE dbo.MFDZ_CR_Preload SET FSTATE='S',FENDED=SYSUTCDATETIME(),FNOTE=N'not-queued'
WHERE FJOB=@job AND FSTATE='Q'""", dict(job=task), True)
            raise
    return task_id


def _preload_status(filters, table_name):
    ctx = this.Context
    name = _text(table_name)
    if not Regex.IsMatch(name, r'\A#?[A-Za-z_][A-Za-z0-9_]*\z'):
        raise ValueError(u'报表结果名无效。')
    scope = _PRELOAD_SCOPE
    info = FormMetaDataCache.GetCachedFormMetaData(ctx, 'MFDZ_CostRestoreFilter').BusinessInfo
    custom = filters.FilterParameter.CustomFilter
    ids = dict((key, _base_id(info, custom, key)) for key in
               ('FACCTGSYSTEMID', 'FACCTGORGID', 'FACCTPOLICYID', 'FCurrencyID'))
    if (int(ids['FACCTGSYSTEMID']) != scope['system'] or int(ids['FACCTPOLICYID']) != scope['policy']
            or int(ids['FCurrencyID']) != scope['currency'] or
            any(_value(info, custom, k) for k in ('F_MFDZ_AnnualSummary','F_MFDZ_RefreshHistory','F_MFDZ_IncludeOpenPeriod'))):
        raise ValueError(u'请使用本组织的标准核算体系、会计政策、币别和默认明细口径。')
    org = int(ids['FACCTGORGID'])
    task = _preload_begin(ctx, ids, scope)
    _preload_sql(ctx, """SELECT CONVERT(int,ROW_NUMBER() OVER(ORDER BY FMONTH)) FIDENTITYID,
CONVERT(nvarchar(6),FMONTH) FPERIOD,CONVERT(nvarchar(20),@number) FORGNUMBER,
CASE FSTATE WHEN 'D' THEN N'已验证直读' WHEN 'W' THEN N'计算中' WHEN 'E' THEN N'待排查'
WHEN 'S' THEN N'已暂停' ELSE N'已排队' END FTASKSTATE,
CONVERT(nvarchar(20),FROWS) FTASKROWS,CONVERT(nvarchar(20),FTRACES) FTASKTRACES,
CASE FSTATE WHEN 'D' THEN N'单月存档及金额核对通过' WHEN 'Q' THEN N'刷新查看进度，关闭页面不影响任务'
WHEN 'W' THEN N'正在计算或复核，请勿重复提交' ELSE FNOTE END FTASKNOTE
INTO [""" + name + """] FROM dbo.MFDZ_CR_Preload WHERE FJOB=@job AND FUSERID=@uid AND FORGID=@org""",
                 dict(job=task,number=scope['numbers'][org],uid=ctx.UserId,org=org), True)
