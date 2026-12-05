import json, tempfile, time, unittest, threading, os
from pathlib import Path
from agent_core import EvidenceReader, TaskRunner, DIAGNOSTIC_TASK, MAX_SCAN_CHARS, Ollama
from agent_core import Registry
def get_job(reg,wid,jid):return json.loads((reg.data_path(wid)/'jobs'/jid/'job.json').read_text(encoding='utf-8'))
def jobs(reg,wid):return list((reg.data_path(wid)/'jobs').glob('*/job.json'))

def response(text='',tool=None,args=None):
    m={'role':'assistant','content':text}
    if tool:m['tool_calls']=[{'function':{'name':tool,'arguments':args or {}}}]
    return {'message':m,'eval_count':50,'prompt_eval_count':100,'eval_duration':5000000000,'done_reason':'stop'}

class MockModel:
    def __init__(self):self.calls=[];self.evidence=None
    def call(self,p,emit,cancel,deadline):
        self.calls.append(p);n=len(self.calls)
        if n==1:return response(tool='list_files')
        if n==2:return response(tool='search_workspace',args={'terms':['Kernel-Boot','Kernel-Power','Power-Troubleshooter','EC','fTPM'],'limit':5})
        last=next(m for m in reversed(p['messages']) if m['role']=='tool');r=json.loads(last['content']);self.evidence=r['matches'][0]['id'];text='Синтетическое событие найдено ['+self.evidence+']. Причина не доказана.';emit({'type':'delta','channel':'content','text':text});return response(text)

class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name).resolve();self.a=self.root/'Argus';self.b=self.root/'Laptop-Diagnostics';self.a.mkdir();self.b.mkdir();(self.a/'project.log').write_text('PRIVATE ARGUS DATA');(self.b/'power.log').write_text('2026-12-04T22:17:00+03:00 Kernel-Power synthetic shutdown\n2026-12-05T05:23:00+03:00 Kernel-Boot synthetic startup\n2026-12-05T05:23:02+03:00 EC synthetic event\n',encoding='utf-16');self.reg=Registry(self.root/'store');self.wa=self.reg.create('Argus',[str(self.a)],'test');self.wb=self.reg.create('Diagnostics',[str(self.b)],'test');self.r=EvidenceReader(self.wb);self.r.index();self.fid=next(iter(self.r.files))
    def tearDown(self):self.tmp.cleanup()
    def test_large_utf16_cursor(self):
        # Match lies after the old first-8-MiB byte ceiling.
        p=self.b/'big.log';line='a'*1000+'\n';p.write_text(line*5000+'FINAL-MARKER\n',encoding='utf-16');r=EvidenceReader(self.wb);r.index();fid=next(i for i,v in r.files.items() if v['path']=='big.log');c=None;found=[]
        for i in range(10):
            v=r.scan(fid,c,['FINAL-MARKER']);found+=v['matches'];c=v['next_cursor'];
            if v['eof']:break
        self.assertEqual(found[0]['line'],5001);self.assertEqual(found[0]['text'],'FINAL-MARKER');self.assertEqual(r.scan(fid,found[0]['cursor'],limit=1)['matches'][0]['id'],found[0]['id']);self.assertGreater(p.stat().st_size,8*1024*1024)
    def test_model_friendly_filters(self):
        for args in ({'query':None,'offset':None,'limit':None},{'query':'*','offset':'0','limit':'100'},{'query':'power','offset':0.0,'limit':100}):
            v=self.r.call('list_files',args);self.assertEqual(v['total'],1);self.assertEqual(v['offset'],0);self.assertLessEqual(v['limit'],30)
        for args in ({'limit':True},{'offset':-1},{'query':[]},{'offset':'x'},{'query':'a'*121}):
            with self.assertRaisesRegex(ValueError,r'list_files\.'):
                self.r.call('list_files',args)
        self.assertEqual(len(self.r.call('read_chunk',{'fid':self.fid,'limit':'100'})['matches']),3)
        self.assertRaises(PermissionError,self.r.call,'write_file',{})
    def test_filter_pagination_and_context_truncation(self):
        for i in range(40):(self.b/f'long-filename-{i:02d}.log').write_text('test')
        r=EvidenceReader(self.wb);r.index();v=r.list_files(None,None,100);self.assertEqual(len(v['files']),30);self.assertEqual(v['next_offset'],30);self.assertEqual(len(r.list_files(offset=v['next_offset'])['files']),11)
        class Fake:
            def __init__(self):self.n=0
            def call(self,p,*args):
                self.n+=1
                if self.n==1:return response(tool='list_files',args={'offset':None,'limit':100})
                data=json.loads(next(m['content'] for m in reversed(p['messages']) if m['role']=='tool'))
                assert not data.get('error'),data
                assert data['offset']==0 and data['next_offset']==len(data['files']),data
                return response('Список получен.')
        j=TaskRunner(self.reg,Fake()).run(self.wb.id,'test',max_calls=3);self.assertFalse(j.get('error'),j)
    def test_workspace_scope(self):
        self.assertEqual(self.r.list_files()['total'],1)
        self.assertFalse(self.r.search_workspace(['PRIVATE ARGUS DATA'])['matches'])
        self.assertRaises(PermissionError,self.r.call,'write_file',{})
        self.assertRaises(PermissionError,self.r.call,'run_command',{})
        self.assertRaises(ValueError,self.r.scan,'../../Argus/project.log')
    def test_cursor_isolation(self):
        x=self.r.scan(self.fid,limit=1);r=EvidenceReader(self.wb);r.index();self.assertRaises(PermissionError,r.scan,self.fid,x['next_cursor'])
    def test_file_changed(self):
        (self.b/'power.log').write_text('replaced data',encoding='utf-16');self.assertRaises(ValueError,self.r.scan,self.fid)
    def test_grant_replaced(self):
        old=self.b.with_name('old');self.b.rename(old);self.b.mkdir();(self.b/'power.log').write_text('other');self.assertRaises(PermissionError,EvidenceReader(self.wb).index)
    def test_reauthorization(self):
        new=self.reg.replace_grants(self.wb.id,[str(self.a)]);r=EvidenceReader(new);r.index();self.assertEqual(r.list_files()['files'][0]['path'],'project.log');self.assertEqual(self.r.list_files()['files'][0]['path'],'power.log')
    def test_multifile_search(self):
        (self.b/'next.txt').write_text('EC test');r=EvidenceReader(self.wb);r.index();res=r.search_workspace(['EC'],limit=1);self.assertEqual(len(res['matches']),1);self.assertFalse(res['eof']);res2=r.search_workspace(['EC'],res['next_cursor']);self.assertTrue(res2['matches']);self.assertNotEqual(res['matches'][0]['file_id'],res2['matches'][0]['file_id'])
    def test_secret_filter(self):
        (self.b/'notes.log').write_text('authorization: Bearer abcsecret\nordinary text');r=EvidenceReader(self.wb);r.index();fid=next(i for i,v in r.files.items() if v['path']=='notes.log');self.assertNotIn('abcsecret',json.dumps(r.scan(fid),ensure_ascii=False))
    def test_mock_end_to_end(self):
        original=(self.b/'power.log').read_bytes();m=MockModel();events=[];j=TaskRunner(self.reg,m).run(self.wb.id,DIAGNOSTIC_TASK,events.append,max_calls=5);self.assertEqual(j['status'],'completed');self.assertIn('[E1]',j['answer']);self.assertTrue(j['evidence']);self.assertEqual(len(m.calls),3);self.assertEqual((self.b/'power.log').read_bytes(),original);self.assertTrue(any(x['type']=='report' for x in events));self.assertEqual(get_job(self.reg,self.wb.id,j['id'])['answer'],j['answer']);self.assertEqual(jobs(self.reg,self.wa.id),[]);self.assertTrue((self.reg.data_path(self.wb.id)/'jobs'/j['id']/'report.md').exists());self.assertNotIn('PRIVATE ARGUS DATA',json.dumps(m.calls,ensure_ascii=False))
    def test_unknown_evidence(self):
        class Fake:
            def call(self,*args):return response('Вывод [E999].')
        j=TaskRunner(self.reg,Fake()).run(self.wb.id,'test',max_calls=2);self.assertEqual(j['status'],'partial');self.assertIn('E999',j['citation_status'])
    def test_chat_no_tools(self):
        w=self.reg.create('Chat',[],'test',mode='chat')
        class Fake:
            def call(self,p,*args):
                assert 'tools' not in p;return response('Hello')
        j=TaskRunner(self.reg,Fake()).run(w.id,'Hello');self.assertEqual(j['status'],'completed');self.assertEqual(j['evidence'],[])
    def test_repeat_and_budget(self):
        class Fake:
            def __init__(self):self.payload=[]
            def call(self,p,*args):self.payload.append(p);return response(tool='list_files') if len(self.payload)<3 else response('Нет выводов.')
        m=Fake();j=TaskRunner(self.reg,m).run(self.wb.id,'test',max_calls=3);self.assertEqual(len(m.payload),3);self.assertNotIn('tools',m.payload[-1]);self.assertTrue(any(e.get('cached') for e in j['events']));self.assertEqual(j['status'],'partial')
    def test_cancel(self):
        runner=TaskRunner(self.reg,MockModel());runner.stop();j=runner.run(self.wb.id,'test');self.assertEqual(j['status'],'cancelled');self.assertTrue(j['error'])
    def test_store_overlap(self):
        self.assertRaises(PermissionError,self.reg.create,'Broad',[str(self.root)],'test')
    def test_revoke_and_settings(self):
        w=self.reg.configure(self.wb.id,'Diagnostics 2','other-model',4096,True);self.assertEqual(w.model,'other-model');self.assertEqual(self.reg.get(self.wa.id).model,'test');w=self.reg.replace_grants(w.id,[]);self.assertEqual(w.grants,());self.assertRaises(PermissionError,TaskRunner(self.reg,MockModel()).run,w.id,'test')
    def test_failed_scan_discards_evidence(self):
        p=self.b/'invalid.log';p.write_bytes(b'first\n'+b'a'*16000+b'\xff');r=EvidenceReader(self.wb);r.index();fid=next(i for i,v in r.files.items() if v['path']=='invalid.log');self.assertRaises(UnicodeError,r.scan,fid,terms=['first']);self.assertEqual(r.evidence,{})
    def test_model_injection_no_command(self):
        class Fake:
            def __init__(self):self.n=0
            def call(self,p,*args):
                self.n+=1
                if self.n==1:return response(tool='run_command',args={'command':'echo unsafe'})
                return response('No evidence')
        j=TaskRunner(self.reg,Fake()).run(self.wb.id,'test',max_calls=3);self.assertTrue(any('не разрешен' in (e.get('error') or '') for e in j['events']));self.assertEqual(j['status'],'partial')
    def test_ollama_http_stream(self):
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        from unittest.mock import patch
        import http.client
        received=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_POST(self):
                received.append((self.path,json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                chunks=[{'message':{'thinking':'test'},'done':False},{'message':{'content':'answer'},'done':False},{'message':{'tool_calls':[{'function':{'name':'list_files','arguments':{}}}]},'done':False},{'done':True,'eval_count':3}]
                raw=b''.join(json.dumps(x).encode()+b'\n' for x in chunks);self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        srv=ThreadingHTTPServer(('127.0.0.1',0),Handler);th=threading.Thread(target=srv.serve_forever,daemon=True);th.start();real=http.client.HTTPConnection;events=[]
        def connect(host,port,**kw):
            self.assertEqual((host,port),('127.0.0.1',11434));return real(host,srv.server_port,**kw)
        try:
            with patch('agent_core.http.client.HTTPConnection',side_effect=connect):r=Ollama().call({'model':'test','messages':[]},events.append,lambda:False,time.monotonic()+3)
            self.assertEqual(received[0][0],'/api/chat');self.assertTrue(received[0][1]['stream']);self.assertEqual(r['message']['content'],'answer');self.assertEqual(r['message']['thinking'],'test');self.assertEqual(len(r['message']['tool_calls']),1);self.assertEqual(len(events),2)
        finally:srv.shutdown();srv.server_close();th.join(2)
if __name__=='__main__':unittest.main()
