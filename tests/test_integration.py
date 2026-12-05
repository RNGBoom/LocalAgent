import base64, hashlib, importlib.util, json, os, sys, time, unittest, zipfile
from pathlib import Path
from unittest.mock import patch
import pytest
import agent_core as core
import agent_app as app
import updater
import release_policy


def backend(tmp):
    root=tmp/'LocalAgentApp';root.mkdir();return app.Backend(root/'data',root)


def ok(b,n,p=None):
    r=b.action(n,p);assert r['ok'],r;return r['value']


def wait(b):
    end=time.monotonic()+10
    while b.busy and time.monotonic()<end:time.sleep(.01)
    assert not b.busy


class Model:
    def __init__(self):self.n=0;self.payload=[]
    def call(self,p,emit,cancel,deadline):
        self.n+=1;self.payload.append(p)
        user=json.loads(p['messages'][-1]['content']);e=user['evidence'][0]
        text=json.dumps({'question_id':user['question_id'],'observations':[{'evidence_id':e['id'],'quote':e['text']}],
                         'contradictions':[]},ensure_ascii=False)
        return {'message':{'role':'assistant','content':text},'done_reason':'stop','eval_count':12,
                'prompt_eval_count':100,'eval_duration':500000000}


def test_original_migration(tmp_path):
    root=tmp_path/'LocalAgentApp';d=root/'data';d.mkdir(parents=True)
    old=[{'id':'one','title':'Argus','messages':[{'role':'user','content':'A'}],'workspace':r'F:\Argus'},{'id':'two','title':'Laptop','messages':[{'role':'user','content':'B'}],'workspace':r'F:\Diag'}]
    (d/'chats.json').write_text(json.dumps(old));(d/'settings.json').write_text(json.dumps({'active_chat':'two','model':'mimo-test','mode':'agent'}));b=app.Backend(d,root)
    assert len(b.chats)==2 and len(b.registry.items)==2 and b.current()['id']=='two';assert all(not w.grants and w.mode=='chat' for w in b.registry.items.values());assert b.current()['messages']==old[1]['messages'];assert json.loads((d/'migration-0.3.3'/'chats.json').read_text())==old
    assert not b.action('select',{'id':'one'})['ok'];assert not b.action('delete',{'id':'one'})['ok'];b2=app.Backend(d,root);assert b2.active=='two'


def test_workspace_research_in_existing_backend(tmp_path):
    b=backend(tmp_path);personal=b.wid;source=tmp_path/'Diagnostics';source.mkdir();(source/'events.log').write_text('2026-12-05T05:23:00+03:00 Kernel-Boot SYNTHETIC\nEC SYNTHETIC\n',encoding='utf-16');before=(source/'events.log').read_bytes()
    r=ok(b,'workspace_create',{'name':'Laptop','mode':'research','paths':[str(source)]});wid=b.wid;cid=b.active;assert r['settings']['mode']=='agent';assert len(r['chats'])==1
    model=Model()
    with patch.object(core,'Ollama',return_value=model):ok(b,'send',{'text':core.DIAGNOSTIC_TASK});wait(b)
    msg=b.current()['messages'][-1];assert msg['evidence'] and msg['status']=='partial';assert msg['job_id'];assert (source/'events.log').read_bytes()==before;assert ok(b,'jobs_list')[0]['status']=='partial';assert ok(b,'get_job',{'id':msg['job_id']})['answer']==msg['content'];assert any(x['type']=='phase' and x.get('phase')=='retrieve' for x in b.poll()['events'])
    ok(b,'settings',{'model':'other','context':4096,'think':True});ok(b,'workspace_select',{'id':personal});assert b.effective()['model']!='other';assert not b.action('get_job',{'id':msg['job_id']})['ok'];assert not b.action('select',{'id':cid})['ok'];ok(b,'workspace_select',{'id':wid});assert b.effective()['model']=='other';ok(b,'workspace_grants',{'paths':[]});assert not b.action('send',{'text':'read'})['ok'];assert not b.action('workspace_grants',{'paths':[str(b.root)]})['ok'];assert not b.action('prepare_runtime',{})['ok']


def test_har_no_raw(tmp_path):
    p=tmp_path/'input';p.mkdir();(p/'x.har').write_text(json.dumps({'log':{'entries':[{'request':{'url':'https://example.test/x?token=SECRET','headers':[{'name':'Authorization','value':'SECRET'}]},'response':{'status':304,'content':{'text':'SECRET'}}}]}}));(p/'tests').mkdir();(p/'tests'/'fixture.har').write_text('{}');reg=core.Registry(tmp_path/'data');w=reg.create('Research',[str(p)],'model');r=core.EvidenceReader(w);r.index();assert len(r.files)==1;fid=next(iter(r.files));assert r.list_files()['files'][0]['path']=='x.har';s=r.inspect_har(fid);assert s['summary']['status_classes']=={'3xx':1};assert 'SECRET' not in json.dumps(s);assert s['matches'][0]['kind']=='har_summary';assert not r.search_workspace(['SECRET'])['matches'];
    with pytest.raises(PermissionError):r.scan(fid)


def make_zip(path,version='0.3.5',extra=None,sign=None,tamper=False):
    files={n:b'# test\n' for n in updater.FILES};meta={'version':version,'product':updater.PRODUCT,'format':1,'sha256':{n:hashlib.sha256(v).hexdigest() for n,v in files.items()}}
    if sign:meta['signature']=base64.b64encode(sign.sign(updater.canonical_manifest(meta))).decode()
    if tamper:files['agent_app.py']=b'# tamper'
    with zipfile.ZipFile(path,'w') as z:
        prefix='LocalAgentApp/versions/'+version+'/'
        for n,b in files.items():z.writestr(prefix+n,b)
        z.writestr(prefix+'manifest.json',json.dumps(meta))
        if extra:z.writestr(extra,'not valid')
    return path


def test_strict_update(tmp_path):
    root=tmp_path/'root';root.mkdir();(root/'current.json').write_text('{"version":"0.3.4"}')
    p=make_zip(tmp_path/'update.zip')
    with pytest.raises(ValueError):
        updater.install_archive(root,p,'0.3.4')
    # Exercise ZIP/manifest checks independently of the cryptographic test below.
    check=release_policy.verify_manifest
    def preview_manifest(meta,version,key,**kwargs):
        return check(meta,version,None,unsigned_preview=True)
    (root/'release-public-key.hex').write_text('11'*32,encoding='ascii')
    with patch.object(updater,'verify_manifest',preview_manifest),patch.object(release_policy,'verify_manifest',preview_manifest):
        for kw in ({'extra':'LocalAgentApp/../escape'},{'extra':'LocalAgentApp/extra.py'},{'tamper':True}):
            make_zip(p,**kw)
            with pytest.raises(ValueError):
                updater.install_archive(root,p,'0.3.4')
            assert json.loads((root/'current.json').read_text())['version']=='0.3.4'
        make_zip(p)
        with patch.object(updater,'activate_prepared',side_effect=OSError('synthetic activation failure')):
            with pytest.raises(OSError):
                updater.install_archive(root,p,'0.3.4')
        assert json.loads((root/'current.json').read_text())['version']=='0.3.4'
        assert updater.install_archive(root,p,'0.3.4')=='0.3.5'
        assert updater.verify_installed(root,'0.3.5')['version']=='0.3.5'
        assert json.loads((root/'pending-update.json').read_text())['previous']=='0.3.4'
        (root/'versions'/'0.3.5'/'agent_app.py').write_text('# tamper')
        with pytest.raises(ValueError):
            updater.verify_installed(root,'0.3.5')


def test_signed_update(tmp_path):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    except ImportError as error:
        raise unittest.SkipTest('cryptography unavailable') from error
    key=Ed25519PrivateKey.generate();root=tmp_path/'root';root.mkdir()
    (root/'current.json').write_text('{"version":"0.3.4"}')
    (root/'release-public-key.hex').write_text(key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex())
    p=tmp_path/'u.zip';make_zip(p)
    with pytest.raises(ValueError):
        updater.install_archive(root,p,'0.3.4')
    make_zip(p,sign=Ed25519PrivateKey.generate())
    with pytest.raises(ValueError):
        updater.install_archive(root,p,'0.3.4')
    make_zip(p,sign=key)
    assert updater.install_archive(root,p,'0.3.4')=='0.3.5'
    updater.verify_installed(root,'0.3.5',True)
    launcher=Path(app.__file__).resolve().parents[2]/'launcher.py'
    spec=importlib.util.spec_from_file_location('signed_launcher',launcher)
    boot=importlib.util.module_from_spec(spec);spec.loader.exec_module(boot)
    assert boot.verify_installed(root,'0.3.5')==updater.verify_installed(root,'0.3.5')


def test_url_guard():
    for url in ('http://github.com/x','https://github.com.evil.test/x','https://github.com@evil.test/x','https://github.com:444/x','file:///tmp/x'):
        with pytest.raises(ValueError):updater.valid_url(url,updater.GITHUB_HOSTS)
    assert updater.valid_url('https://release-assets.githubusercontent.com/x',updater.GITHUB_HOSTS)


def test_bootstrap_recovery_and_rollback(tmp_path):
    launcher=Path(app.__file__).resolve().parents[2]/'launcher.py'
    spec=importlib.util.spec_from_file_location('test_launcher',launcher)
    boot=importlib.util.module_from_spec(spec);spec.loader.exec_module(boot)
    boot.ROOT=tmp_path
    # Start with staged files after a simulated crash before current.json was replaced.
    pending={'previous':'0.3.7','version':'0.3.8'}
    target=tmp_path/'versions'/'0.3.8';target.mkdir(parents=True)
    boot.atomic(tmp_path/'current.json',{'version':'0.3.7'})
    boot.atomic(tmp_path/'pending-update.json',pending)
    with patch.object(boot,'verify_installed') as verify:
        assert boot.recover_prepared(boot.current_version(),pending)=='0.3.8'
        verify.assert_called_once_with(tmp_path,'0.3.8')
        with patch.object(boot,'supported_python',return_value=True),patch.object(boot,'supervise',side_effect=[(1,False),(0,True)]),patch.object(sys,'argv',[str(launcher)]):
            assert boot.main()==0
        assert boot.current_version()=='0.3.7'
        assert not (tmp_path/'pending-update.json').exists()


def test_explicit_unsigned_preview(tmp_path):
    root=Path(app.__file__).resolve().parents[2]
    with pytest.raises(ValueError):
        updater.verify_installed(root,app.VERSION,require_signature=True)
    assert updater.verify_installed(root,app.VERSION,require_signature=False)['version']==app.VERSION
    launcher=root/'launcher.py'
    spec=importlib.util.spec_from_file_location('test_policy_launcher',launcher)
    boot=importlib.util.module_from_spec(spec);spec.loader.exec_module(boot)
    with pytest.raises(ValueError):
        boot.verify_installed(root,app.VERSION)
    assert boot.verify_installed(root,app.VERSION,require_signature=False)['version']==app.VERSION


def test_dependency_hashes(tmp_path):
    spec=app.PACKAGES[0];assert len(app.PACKAGES)==13 and all(len(x[3])==64 for x in app.PACKAGES)
    meta={'urls':[{'filename':spec[2],'digests':{'sha256':spec[3]},'size':3,'url':'https://files.pythonhosted.org/x'}]}
    with patch.object(updater,'fetch',side_effect=[json.dumps(meta).encode(),b'bad']):
        with pytest.raises(ValueError):app.package_download(spec,tmp_path)


def test_workspace_path_preflight(tmp_path):
    b=backend(tmp_path);src=tmp_path/'source';src.mkdir()
    before=b.state();v=ok(b,'workspace_check_path',{'path':str(src)})
    assert v['path']==str(src.resolve()) and v['kind']=='directory'
    assert b.state()['workspaces']==before['workspaces']
    assert not b.action('workspace_check_path',{'path':str(src/'missing')})['ok']
    assert not b.action('workspace_check_path',{'path':str(b.root)})['ok']
    assert not b.action('workspace_check_path',{'path':'relative'})['ok']
