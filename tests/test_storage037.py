import json
from pathlib import Path
import tempfile
from unittest.mock import patch

import agent_app as app
import agent_core as core
import research_pipeline as pipe
from test_integration import ok, wait


def test_transaction_restores_state_on_write_failure(tmp_path):
    backend=app.Backend(tmp_path/'data',tmp_path,runner=lambda *a,**k:None)
    before=backend.state()
    write=backend.store.write_state
    def fail_after_sql(db,settings,chats,workspaces):
        write(db,settings,chats,workspaces)
        raise OSError('simulated commit failure')
    with patch.object(backend.store,'write_state',side_effect=fail_after_sql):
        result=backend.action('send',{'text':'This write must roll back','request_id':'0'*32})
    assert not result['ok']
    assert backend.state()['messages']==before['messages']
    assert app.Backend(tmp_path/'data',tmp_path).state()['messages']==before['messages']


def test_resending_request_id_is_idempotent(tmp_path):
    calls=[]
    def mock(ws,text,opts,**kwargs):
        calls.append(text)
        return {'answer':'Synthetic reply'}
    b=app.Backend(tmp_path/'data',tmp_path,runner=mock)
    request={'text':'Repeat-safe fixture','request_id':'e'*32}
    ok(b,'send',request)
    ok(b,'send',request)
    wait(b)
    ok(b,'send',request)
    again=app.Backend(tmp_path/'data',tmp_path,runner=mock)
    ok(again,'send',request)
    assert calls==[request['text']] and len(again.state()['messages'])==2


def test_recovery_keeps_confirmed_results_and_no_duplicate_turns(tmp_path):
    src=tmp_path/'sources';src.mkdir()
    root=tmp_path/'app'
    b=app.Backend(root/'data',root)
    ok(b,'workspace_create',{'name':'Research','mode':'research','paths':[str(src)]})
    chat=b.current()
    spec=pipe.resolve_task('Find synthetic records',b.wid,chat['id'],[])
    jid='1'*32
    chat['messages'].append({'role':'user','content':spec.goal,'job_id':jid,'request_id':'a'*32})
    job={'id':jid,'title':spec.goal,'workspace_id':b.wid,'created_at':'2026-01-01','status':'running',
         'task_spec':pipe.asdict(spec),'answer':'Committed first section','evidence':[{'id':'E1','text':'Recognizable record'}]}
    b.save(job)
    recovered=app.Backend(root/'data',root)
    data=ok(recovered,'get_job',{'id':jid})
    assert data['status']=='interrupted' and data['evidence'][0]['text']=='Recognizable record'
    assert recovered.current()['messages'][-1]['content']=='Committed first section'
    assert len(app.Backend(root/'data',root).current()['messages'])==2


def test_poll_offsets_signal_missing_range(tmp_path):
    b=app.Backend(tmp_path/'data',tmp_path)
    b.event_base=5
    b.emit({'type':'phase','text':'Example'})
    assert b.poll(1)['gap'] and b.poll(9)['gap']
    result=b.poll(5)
    assert not result['gap'] and result['offset']==6 and len(result['events'])==1


def test_repeated_legacy_import_preserves_original_files(tmp_path):
    root=tmp_path/'app'; data=root/'data'; data.mkdir(parents=True)
    chats=[{'id':'old','title':'Legacy title','messages':[{'role':'user','content':'Пример'}],'workspace':'Synthetic'}]
    marker=json.dumps(chats,ensure_ascii=False).encode()
    (data/'chats.json').write_bytes(marker)
    for _ in range(2):
        b=app.Backend(data,root)
        assert [x['id'] for x in b.chats]==['old']
        assert b.current()['messages']==chats[0]['messages']
        assert len(b.registry.items)==1
    assert (data/'chats.json').read_bytes()==marker
