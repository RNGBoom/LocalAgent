import json, time
from pathlib import Path
import pytest
import agent_core as core
from test_research import response

def setup(tmp, files, context=4096):
    p=tmp/'inputs';p.mkdir()
    for name,value in files.items():(p/name).write_text(value,encoding='utf-8')
    reg=core.Registry(tmp/'data');w=reg.create('Research',[str(p)],'mock',context,True);r=core.EvidenceReader(w);r.index();return reg,w,r

def test_read_page_no_loss_no_reread(tmp_path):
    reg,w,r=setup(tmp_path,{'long.txt':'\n'.join(f'{i:02} '+str(i%10)*480 for i in range(1,13))})
    args={'fid':'F1','cursor':None,'limit':12};raw=core.tool_result(r,'read_chunk',args);first=core.deliver(r,'read_chunk',args,raw,2048);before=r.scanned;seen=[];page=first
    assert first['remaining_buffered']>0
    for _ in range(12):
        seen.extend(x['id'] for x in page['matches']);c=page['next_cursor']
        if not c or not c.startswith('D'):break
        args={**args,'cursor':c};page=core.deliver(r,'read_chunk',args,core.tool_result(r,'read_chunk',args),2048)
    assert seen==[e['id'] for e in raw['matches']];assert len(seen)==12;assert r.scanned==before
    assert page['next_cursor']==raw['next_cursor']
    assert all(len(e['text'])==483 for e in raw['matches'])
    with pytest.raises(PermissionError):core.tool_result(r,'search_text',{'fid':'F1','cursor':first['next_cursor'],'limit':12,'terms':['1']})
    r2=core.EvidenceReader(w);r2.index()
    with pytest.raises(PermissionError):core.tool_result(r2,'read_chunk',{'fid':'F1','cursor':first['next_cursor'],'limit':12})

def test_workspace_page_no_loss(tmp_path):
    reg,w,r=setup(tmp_path,{'a.log':'\n'.join('MATCH '+str(i)*480 for i in range(9)),'b.log':'MATCH last'})
    a={'terms':['match'],'cursor':None,'limit':12};raw=core.tool_result(r,'search_workspace',a);page=core.deliver(r,'search_workspace',a,raw,2048);before=r.scanned;seen=[]
    for _ in range(12):
        seen.extend(x['id'] for x in page['matches']);c=page['next_cursor']
        if not c or not c.startswith('D'):break
        a={**a,'cursor':c};page=core.deliver(r,'search_workspace',a,core.tool_result(r,'search_workspace',a),2048)
    assert seen==[e['id'] for e in raw['matches']];assert r.scanned==before;assert page['next_cursor']==raw['next_cursor'];assert page['eof']==raw['eof']

def test_search_boundary_and_blank_rows(tmp_path):
    _,w,r=setup(tmp_path,{'a.log':'\n\n'+'a'*1020+'NEEDLE-across-boundary'+'b'*100+'\n\nlast\n'})
    result=r.scan('F1',terms=['NEEDLE-across-boundary']);assert len(result['matches'])==1;assert 'NEEDLE-across-boundary' in result['matches'][0]['text'];assert result['matches'][0]['line']==3
    rows=r.scan('F1',limit=12)['matches'];assert all(e['text'].strip() for e in rows);assert rows[-1]['line']==5

def test_workspace_coverage_counts(tmp_path):
    _,w,r=setup(tmp_path,{'a.har':'{}','b.txt':'plain','c.log':'MATCH'});v=r.search_workspace(['match'],limit=12)
    assert v['completed_files']==2 and v['skipped_files']==1 and v['failed_files']==0 and v['eof']

def test_recovery_replay_real_trace(tmp_path):
    trace=json.loads((Path(__file__).parent/'fixtures'/'loop_trace.json').read_text())['rounds']
    files={f'{i:03}-generic.log':'Synthetic header\n\nNo diagnostic conclusion.\n' for i in range(1,234)}
    files['100-power-shutdown-2026.log']='2026-12-04T22:17:00+03:00 Kernel-Power synthetic shutdown\n'
    files['101-boot-2026.log']='2026-12-05T05:23:00+03:00 Kernel-Boot synthetic startup\n'
    files['102-acpi.log']='2026-12-05T05:23:02+03:00 ACPI embedded controller synthetic\n'
    files['103-keyboard.log']='2026-12-05T05:23:03+03:00 keyboard synthetic\n'
    reg,w,_=setup(tmp_path,files,8192)
    class Replay:
        def __init__(self):self.payload=[];self.explore=0;self.report=0
        def call(self,p,*args):
            self.payload.append(p)
            if 'tools' in p:
                x=trace[self.explore];self.explore+=1;return {'message':{'role':'assistant','tool_calls':x},'done_reason':'stop'}
            self.report+=1
            assert all(m['role'] in ('user','system') for m in p['messages'])
            assert 'Kernel-Power synthetic shutdown' in p['messages'][-1]['content']
            # Deliberately keep malfunctioning after tools are disabled.
            return response(tool='list_files',args={'query':'log','limit':30})
    m=Replay();j=core.TaskRunner(reg,m).run(w.id,core.DIAGNOSTIC_TASK)
    print('TRACE REPLAY',m.explore,m.report,j['tool_stats'],j['coverage'])
    assert m.explore<=7 and m.report==2 and len(m.payload)<18
    assert j['tool_stats']['recovery_used'] and j['tool_stats']['cache_hits']>=4
    assert j['status']=='partial' and j['answer_origin']=='program_fallback' and j['answer']
    assert any('synthetic shutdown' in x['text'] for x in j['evidence']);assert all(x['text'].strip() for x in j['evidence'])
    assert all(x['text'].startswith('Synthetic') or x['text'].startswith('No diagnostic') or 'synthetic' in x['text'].lower() for x in j['evidence'])
    assert (reg.data_path(w.id)/'jobs'/j['id']/'report.md').exists()

def test_fresh_report_rejects_bad_reference_and_then_succeeds(tmp_path):
    reg,w,r=setup(tmp_path,{'power.log':'Kernel-Power synthetic event'})
    class Fake:
        def __init__(self):self.n=0;self.f=0
        def call(self,p,*args):
            self.n+=1
            if 'tools' in p:return response(tool='search_workspace',args={'terms':['kernel-power']})
            self.f+=1;assert all(m['role'] in ('system','user') for m in p['messages']);assert 'synthetic event' in p['messages'][-1]['content']
            return response('Ложный [E999].' if self.f==1 else 'Событие найдено [E1]. Причина неизвестна.')
    m=Fake();j=core.TaskRunner(reg,m).run(w.id,'Kernel-Power shutdown and boot',max_calls=8)
    assert m.f==2 and j['answer_origin']=='model_report' and j['status']=='partial' and '[E999]' not in j['answer'];assert 'E999' in j['citation_status']

def test_semantic_normalization(tmp_path):
    assert core.normalize_call('list_files',{'query':' * ','limit':'100','offset':None})==core.normalize_call('list_files',{'query':'','limit':30,'offset':0})
    assert core.normalize_call('search_workspace',{'terms':['BOOT','ACPI','boot']})==core.normalize_call('search_workspace',{'terms':['acpi','boot'],'cursor':None,'limit':8})

def test_no_privileged_scan_budget_from_model(tmp_path):
    _,w,r=setup(tmp_path,{'a.log':'match'});
    with pytest.raises(ValueError):r.call('search_text',{'fid':'F1','terms':['match'],'scan_budget':99999999})

def test_cancelled_research_keeps_partial_report(tmp_path):
    reg,w,r=setup(tmp_path,{'a.log':'match'});runner=core.TaskRunner(reg);runner.stop();j=runner.run(w.id,'test');assert j['status']=='cancelled';assert j['answer_origin']=='program_fallback';assert j['answer']

def test_ollama_hard_deadline_on_silent_connection(monkeypatch):
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    import http.client, threading
    released=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200);self.send_header('Content-Length','100');self.end_headers();self.wfile.flush();released.wait(3)
    srv=ThreadingHTTPServer(('127.0.0.1',0),Handler);th=threading.Thread(target=srv.serve_forever,daemon=True);th.start();original=http.client.HTTPConnection
    monkeypatch.setattr(core.http.client,'HTTPConnection',lambda host,port,**kw:original(host,srv.server_port,**kw))
    start=time.monotonic()
    try:
        with pytest.raises(TimeoutError):core.Ollama().call({'model':'mock','messages':[]},lambda e:None,lambda:False,time.monotonic()+.25)
        assert time.monotonic()-start<1.5
    finally:released.set();srv.shutdown();srv.server_close();th.join(2)

def test_recovery_report_keeps_late_matching_text(tmp_path):
    _,w,r=setup(tmp_path,{'power.log':'a'*1020+'Kernel-Power shutdown'+'b'*100})
    r.scan('F1',terms=['Kernel-Power']);pack=core.evidence_pack(r,'Kernel-Power shutdown',4000)
    assert 'Kernel-Power' in pack[0]['text'] and pack[0]['excerpt_truncated']

def test_progress_not_just_rescanned_characters(tmp_path):
    reg,w,_=setup(tmp_path,{'power.log':'nothing relevant here'})
    class ChangingQueries:
        def __init__(self):self.n=0;self.reports=0
        def call(self,p,*args):
            if 'tools' in p:
                self.n+=1;return response(tool='search_text',args={'fid':'F1','terms':['no-match-'+str(self.n)]})
            self.reports+=1;return response('Нет подтвержденных событий.')
    m=ChangingQueries();j=core.TaskRunner(reg,m).run(w.id,'Kernel-Power shutdown and boot')
    assert m.n==3 and m.reports==1 and j['tool_stats']['recovery_used'] and j['status']=='partial'
