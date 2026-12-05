import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

import actor
import agent_app as app
import browser_actor as browser
import pytest
import updater


def test_scope_and_task_validation(tmp_path):
    root=tmp_path/'app';root.mkdir();src=tmp_path/'records';src.mkdir()
    a=actor.Actor(root)
    with pytest.raises(PermissionError):a.init('argus',[str(src)],'mock')
    with pytest.raises(PermissionError):a.init('argus',[str(root)],'mock',confirm=True)
    with pytest.raises(PermissionError):a.init('argus',[],'mock','https://example.test/',confirm=True)
    a.init('argus',[str(src)],'mock',confirm=True)
    with pytest.raises(FileExistsError):a.init('argus',[str(src)],'mock',confirm=True)
    task={'schema':1,'kind':'research','goal':'pagination'}
    with pytest.raises(ValueError):a.submit('argus',{**task,'source':str(tmp_path)})
    with pytest.raises(PermissionError):a.submit('argus',{**task,'use_model':True})
    with pytest.raises(PermissionError):a.submit('argus',{**task,'kind':'browser_catalog'})
    j=a.submit('argus',task)['job_id'];assert a.status('argus',j)['status']=='queued'
    with pytest.raises(ValueError):a.status('argus','../evil')
    a.init('other',[str(src)],'mock',confirm=True)
    with pytest.raises(FileNotFoundError):a.status('other',j)
    a.cancel('argus',j);assert a.run('argus',j)['status']=='cancelled';assert a.result('argus',j)['status']=='cancelled'


def test_cli_end_to_end(tmp_path):
    installed=Path(app.__file__).resolve().parents[2]
    root=tmp_path/'App';shutil.copytree(installed,root,ignore=shutil.ignore_patterns('data','runtime','__pycache__'))
    source=tmp_path/'input';source.mkdir();(source/'file.txt').write_text('Synthetic pagination next_cursor API /api/items',encoding='utf-8')
    task=tmp_path/'task.json';task.write_text(json.dumps({'schema':1,'kind':'research','goal':'pagination','seconds':30}),encoding='utf-8')
    def cli(*args,code=0):
        p=subprocess.run([sys.executable,'-I','-B',str(root/'launcher.py'),'--dev-preview','--actor',*args],capture_output=True,timeout=45)
        assert p.returncode==code,p.stderr.decode(errors='replace');return json.loads(p.stdout)
    cli('--profile','argus','init','--source',str(source),'--confirm')
    j=cli('--profile','argus','submit',str(task))['job_id'];assert cli('--profile','argus','status',j)['status']=='queued'
    assert cli('--profile','argus','run',j,code=2)['status']=='partial'
    result=cli('--profile','argus','result',j);assert result['evidence'] and 'next_cursor' in json.dumps(result)
    assert result['metrics']==[];assert cli('--profile','argus','run',j,code=2)['status']=='partial'
    assert not (root/'data'/'state-v1.sqlite3').exists()


def test_interrupted_recovery(tmp_path):
    root=tmp_path/'app';root.mkdir();src=tmp_path/'src';src.mkdir();a=actor.Actor(root);a.init('x',[str(src)],'mock',confirm=True)
    state=a.submit('x',{'schema':1,'kind':'research','goal':'x'});jid=state['job_id'];folder=a.path('x',jid)
    updater.atomic_json(folder/'state.json',{**state,'status':'running'});updater.atomic_json(folder/'checkpoint.json',{'evidence':[{'id':'E1','text':'fixture'}]})
    assert a.run('x',jid)['status']=='interrupted';assert a.result('x',jid)['evidence'][0]['id']=='E1'
    assert (folder/'cancel.json').exists()


def test_broker_http_and_secret_projection():
    log=[]
    with browser.lab_site(log=log) as url:
        origin,_=browser.approved_url(url);b=browser.LabBroker(origin,time.monotonic()+10,lambda:False)
        status,media,raw=b.fetch(url,'GET','document');assert status==200 and media=='text/html' and b'TOKEN-FAKE-LAB' in raw
        status,media,raw=b.fetch(origin+'/api/items?page=1&token=PRIVATE-VALUE','GET','fetch');assert status==200
        record=b.evidence[-1];assert record['route']=='/api/items' and record['query_names']==['page']
        out=json.dumps(b.evidence);assert 'TOKEN-FAKE-LAB' not in out and 'PRIVATE-CURSOR-FAKE' not in out and 'access_token' not in out and 'PRIVATE-VALUE' not in out
        for denied in ('http://127.0.0.1:1024/','https://example.test/','http://127.0.0.1:1/','file:///etc/passwd','http://127.0.0.1@evil.test:1234/'):
            with pytest.raises((PermissionError,ValueError)):b.fetch(denied,'GET','document')
        with pytest.raises(PermissionError):b.fetch(url,'POST','fetch')
        assert len(log)==2 and all(method=='GET' for method,_ in log)


def test_broker_stops_429_without_retry():
    log=[]
    with browser.lab_site(rate_limit=True,log=log) as url:
        origin,_=browser.approved_url(url);b=browser.LabBroker(origin,time.monotonic()+10,lambda:False)
        b.fetch(url,'GET','document')
        with pytest.raises(InterruptedError):b.fetch(origin+'/api/items?page=1','GET','fetch')
        assert b.stopped=='http_429' and b.evidence[-1]['status']==429
        with pytest.raises(InterruptedError):b.fetch(url,'GET','document')
        assert len(log)==2


def test_browser_body_budget():
    with browser.lab_site() as url:
        origin,_=browser.approved_url(url);b=browser.LabBroker(origin,time.monotonic()+10,lambda:False)
        with patch.object(browser,'MAX_BODY',10):
            with pytest.raises(InterruptedError):b.fetch(url,'GET','document')
        assert b.stopped=='body_limit' and b.bytes_read==11


# A deterministic simulator of the Playwright adapter, exercising the real HTTP broker.
# This is NOT a native browser integration test. Live HTTP navigation is separately gated.
class SimRoute:
    def __init__(self,url,resource):
        from types import SimpleNamespace
        self.request=SimpleNamespace(url=url,resource_type=resource,method='GET');self.body=b'';self.aborted=False
    def fulfill(self,**kwargs):self.body=kwargs['body']
    def abort(self):self.aborted=True

class SimPage:
    def __init__(self,ctx):self.ctx=ctx
    def goto(self,url,**kwargs):
        from urllib.parse import urlsplit
        self.url=url;u=urlsplit(url);origin=f'{u.scheme}://{u.netloc}';r=SimRoute(url,'document');self.ctx.handler(r)
        if r.aborted:raise RuntimeError('navigation denied')
        if u.path=='/catalog':
            r=SimRoute(origin+'/api/items?'+u.query,'fetch');self.ctx.handler(r)
            if r.aborted:raise RuntimeError('fetch denied')
    def wait_for_timeout(self,ms):pass
    def evaluate(self,script):
        from urllib.parse import urlsplit
        u=urlsplit(self.url);origin=f'{u.scheme}://{u.netloc}'
        links=[] if u.path=='/item/101' else [{'url':origin+'/item/101','rel':['item'],'item':True}]
        if u.path=='/catalog' and 'page=2' not in u.query:links.append({'url':origin+'/catalog?page=2','rel':['next'],'item':False})
        return {'links':links,'cards':1,'forms':0}

class SimContext:
    def route(self,pattern,handler):self.handler=handler
    def route_web_socket(self,*args):pass
    def new_page(self):return SimPage(self)
    def on(self,*args):pass
    def close(self):pass
class SimBrowser:
    def new_context(self,**kwargs):return SimContext()
    def close(self):pass

@pytest.mark.parametrize('limited',[False,True])
def test_catalog_orchestration_simulated(limited):
    pytest.importorskip('playwright')
    log=[]
    with browser.lab_site(rate_limit=limited,log=log) as url:
        result=browser.inspect_catalog(url,launch=lambda p:SimBrowser(),choose=lambda opts,deadline:999)
    assert 'TOKEN-FAKE-LAB' not in json.dumps(result)
    if limited:assert result['stop_reason']=='http_429' and len(log)==2
    else:
        assert result['status']=='completed',result
        assert result['coverage']['pages']==3 and result['coverage']['requests']==5
        assert result['decisions'][0]['selected']==0
        assert all(result['observations'].values())
        assert '/api/items' in browser.format_brief(result)


def test_browser_dom_script_offline():
    pytest.importorskip('playwright')
    from playwright.sync_api import sync_playwright
    exe=shutil.which('chromium')
    if not exe:pytest.skip('Chromium not installed')
    with sync_playwright() as p:
        br=p.chromium.launch(executable_path=exe,headless=True,chromium_sandbox=False)
        try:
            page=br.new_page();page.set_content('<a rel="next" href="/catalog?page=2">Next</a><a data-item href="/item/1">Item</a><form></form>')
            row=page.evaluate(browser.DOM_SCRIPT);assert row['cards']==1 and row['forms']==1 and row['links'][0]['rel']==['next']
        finally:br.close()


def test_completed_checkpoint_survives_failed_state_commit(tmp_path):
    root=tmp_path/'app';root.mkdir();src=tmp_path/'src';src.mkdir();a=actor.Actor(root);a.init('x',[str(src)],'mock',confirm=True)
    state=a.submit('x',{'schema':1,'kind':'research','goal':'x'});jid=state['job_id'];folder=a.path('x',jid)
    updater.atomic_json(folder/'state.json',{**state,'status':'running'})
    updater.atomic_json(folder/'result.json',{'schema':1,'profile':'x','job_id':jid,'kind':'research','status':'partial','evidence':[{'id':'E1','text':'fixture'}]})
    assert a.run('x',jid)['status']=='partial';assert a.result('x',jid)['evidence'][0]['text']=='fixture'
    a.disable('x')
    with pytest.raises(PermissionError):a.submit('x',{'schema':1,'kind':'research','goal':'x'})
    assert a.result('x',jid)['status']=='partial'


def test_lab_desktop_action(tmp_path):
    root=tmp_path/'app';root.mkdir();b=app.Backend(root/'data',root)
    assert not b.action('actor_demo',{})['ok']
    with patch.object(actor,'demo',return_value={'status':'completed','coverage':{'requests':5,'pages':3},'markdown':'SYNTHETIC'}):
        assert b.action('actor_demo',{'confirm':True})['ok']
        end=time.monotonic()+3
        while b.update_busy and time.monotonic()<end:time.sleep(.02)
    assert b.action('actor_demo_state')['value']['markdown']=='SYNTHETIC'


def test_argus_client_offline_har(tmp_path):
    import importlib.util
    source=tmp_path/'input';source.mkdir();har={'log':{'entries':[{'request':{'url':'https://example.test/api/items?page=2&token=FAKE-PRIVATE-TOKEN','method':'GET','headers':[{'name':'Authorization','value':'FAKE-PRIVATE-TOKEN'}]},'response':{'status':200,'content':{'mimeType':'application/json','text':'FAKE-PRIVATE-TOKEN'}}}]}}
    (source/'synthetic.har').write_text(json.dumps(har),encoding='utf-8')
    root=tmp_path/'app';shutil.copytree(Path(app.__file__).resolve().parents[2],root,ignore=shutil.ignore_patterns('data','runtime','__pycache__'))
    actor.Actor(root).init('argus',[str(source)],'mock',confirm=True)
    path=Path(__file__).resolve().parents[1]/'examples'/'argus_client.py';spec=importlib.util.spec_from_file_location('argus_client',path);clientmod=importlib.util.module_from_spec(spec);spec.loader.exec_module(clientmod)
    client=clientmod.LocalAgentClient(root,'argus',(sys.executable,),preview=True)
    jid=client.submit({'schema':1,'kind':'research','goal':'Исследуй HAR: маршруты API и пагинация','seconds':30});client.run(jid);r=client.result(jid)
    assert r['evidence'] and '/api/items' in json.dumps(r) and 'FAKE-PRIVATE-TOKEN' not in json.dumps(r)
