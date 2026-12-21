"""Build a temporary, explicit opt-in backfill against verified current metadata."""
from pathlib import Path
from copy import deepcopy
import xml.etree.ElementTree as ET
import time
from stage_archive import FILTER, REPORT, CONTROL, update, structure, unique

KEY='F_MFDZ_PreloadMonths'
CAPTION='后台预存本组织全部已结账月份'
FIXED_IDS=('8dff9553-7744-4dd9-a9d0-013552e1630a','c783bf6a-1d04-4fc6-9bc5-2786aa2ad28f')

def _hook(source, entry, command):
    line='def '+entry+':\n'
    if source.count(line)!=1:raise ValueError('Ambiguous or missing entry')
    return source.replace(line,line+'    if _preload_selected(filters):\n        return '+command+'\n')

def render(source, scope):
    if (not scope.get('dc') or not scope.get('batch') or not scope.get('periods')
            or not scope.get('numbers') or len(scope['dc'])>64 or len(scope['batch'])>64
            or not all(type(scope.get(k)) is int and scope[k]>0
                       for k in ('user','lcid','system','policy','currency'))):
        raise ValueError('Missing operator scope')
    if '_PRELOAD_SCOPE' in source or KEY in source:
        raise ValueError('Maintenance service is already installed')
    for org,periods in scope['periods'].items():
        if type(org) is not int or org<=0 or org not in scope['numbers'] or not periods or len(set(periods))!=len(periods) or not all(
                isinstance(p,int) and 190001<=p<=999912 and 1<=p%100<=12 for p in periods):
            raise ValueError('Incorrect org or period')
    original=_hook(source,'GetReportHeaders(filters)','_preload_headers()')
    original=_hook(original,'BuilderReportSqlAndTempTable(filters, tableName)','_preload_status(filters, tableName)')
    if scope.get('retry_jobs'):
        if not set(scope['retry_jobs']).issubset(scope['periods']):
            raise ValueError('Unlisted retry organization')
        line='        _build_report(filters, tableName, mark)\n'
        if original.count(line)!=1:
            raise ValueError('Missing normal worker call site')
        original=original.replace(line,line+'        _preload_recover(filters, mark)\n')
    result=original+'\n_PRELOAD_SCOPE = '+ascii(scope)+'\n'+Path(__file__).with_name('preload_worker.py').read_text()
    compile(result,'<monthly backfill>','exec')
    return result

def add_field(root):
    if any(n.text==KEY or n.text in FIXED_IDS for n in root.iter()):
        raise ValueError('Existing batch field')
    for i,(path,kind) in enumerate([('.//Elements','CheckBoxField'),('.//LayoutInfo/Appearances','CheckBoxFieldAppearance')]):
        parent=unique(root.findall(path),path)
        old=unique([f for f in parent.findall(kind) if f.findtext('Key')==CONTROL],kind)
        field=deepcopy(old)
        field.find('Key').text=KEY
        field.find('Id').text=FIXED_IDS[i]
        if not i:
            for name in ('PropertyName','FieldName'):
                field.find(name).text=KEY
            field.find('Name').text=CAPTION
            field.find('./DefValue/DefaultValue/Value').text='False'
        else:
            assert old.findtext('Container')=='FCUSTOMPANEL' and old.findtext('Top')=='390'
            old.find('Width').text='298'
            for k,v in (('Caption',CAPTION),('Left','423'),('Width','260')):
                field.find(k).text=v
        parent.insert(list(parent).index(old)+1,field)

def build(backup,dest,source,scope):
    if backup.resolve()==dest.resolve():
        raise ValueError('Keep original exports separate')
    code=render(source,scope)
    dest.mkdir(parents=True,exist_ok=True)
    for key in (REPORT,FILTER):
        root=ET.parse(backup/(key+'.dym')).getroot()
        update(root,key,code,source)
        if key==FILTER:add_field(root)
        path=dest/(key+'.dym')
        path.write_text(ET.tostring(root,encoding='unicode'),encoding='utf-16')
        assert structure(ET.parse(path).getroot())==structure(root)
        if key==REPORT:
            target=unique([p for p in ET.parse(path).findall('.//SysReportServicePlugins/PlugIn')
                           if p.findtext('ClassName')=='MFDZ_CostRestoreService'], 'service')
            if target.findtext('PyScript')!=code:
                raise ValueError('Service source changed during staging')
    return code


def finish(backup, live, dest, expected, service):
    """Take out just the temporary entry point, refusing unrelated edits."""
    if dest.resolve() in (backup.resolve(), live.resolve()):
        raise ValueError('Retain the original and current exports')
    if KEY in service or '_PRELOAD_SCOPE' in service or not expected:
        raise ValueError('Expected the standard service and a known temporary version')
    compile(service, '<normal report>', 'exec')
    documents = {}
    for name in (REPORT, FILTER):
        current = ET.parse(live / (name+'.dym')).getroot()
        original = ET.parse(backup / (name+'.dym')).getroot()
        expected_doc = deepcopy(original)
        if name == REPORT:
            before = unique([p for p in original.findall('.//SysReportServicePlugins/PlugIn')
                             if p.findtext('ClassName') == 'MFDZ_CostRestoreService'], 'service')
            update(expected_doc, name, expected, before.findtext('PyScript'))
        else:
            add_field(expected_doc)
        # Allow version counters to advance, while rejecting changes in any
        # other property (including menu/permission registrations).
        versions = []
        for key in ('FMAINVERSION','FVERSION'):
            path = './SQLData/Comment/'+key
            version = unique(current.findall(path), key).text
            versions.append(int(version))
            unique(expected_doc.findall(path), key).text = version
        if structure(current) != structure(expected_doc):
            raise ValueError('Live metadata changed: '+name)
        if name == REPORT:
            update(current, name, service, expected)
            documents[name] = current
        else:
            version = max(max(versions)+1, time.time_ns()//100+621355968000000000)
            for key in ('FMAINVERSION','FVERSION'):
                unique(original.findall('./SQLData/Comment/'+key), key).text = str(version)
            documents[name] = original
    dest.mkdir(parents=True,exist_ok=True)
    for key,doc in documents.items():
        file = dest / (key+'.dym')
        file.write_text(ET.tostring(doc,encoding='unicode'),encoding='utf-16')
        if structure(ET.parse(file).getroot()) != structure(doc):
            raise ValueError('Invalid metadata encoding')
