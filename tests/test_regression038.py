"""Counter-review regressions: synthetic data only, no Ollama or network."""
import json
from dataclasses import replace
from pathlib import Path
import time
import re
import pytest
import agent_core as core
import research_pipeline as pipe


def workspace(tmp_path, files, goal):
    folder=tmp_path/'inputs';folder.mkdir()
    for name,value in files.items():
        (folder/name).write_text(value,encoding='utf-8')
    registry=core.Registry(tmp_path/'data');space=registry.create('Research',[str(folder)],'mock')
    return registry,space,pipe.resolve_task(goal,space.id,'chat',[])


def read(reg,space,spec):
    reader=core.EvidenceReader(space);reader.index()
    return pipe.retrieve(reader,spec.questions,lambda:None,date_start=spec.date_start,date_end=spec.date_end)


class Model:
    def __init__(self, func): self.func=func; self.calls=[]
    def call(self,payload,emit,cancel,deadline):
        q=json.loads(payload['messages'][-1]['content']); self.calls.append((q,payload,deadline-time.monotonic()))
        return {'message':{'content':json.dumps(self.func(q),ensure_ascii=False)},'done_reason':'stop','eval_count':80,'eval_duration':10_000_000_000}


def answer(q,text=None,quote=None,status='answer',terms=()):
    e=q['evidence'][0]
    return {'question_id':q['question_id'],'observations':[{'evidence_id':e['id'],'quote':quote if quote is not None else e['text'][:420]}],
            'contradictions':[],'assessment':{'status':status,'text':text or 'Сведения требуют проверки.','refs':[e['id']]},'followup_terms':list(terms)}


def test_single_letter_and_legacy_schema_not_complete(tmp_path):
    reg,space,spec=workspace(tmp_path,{'event.log':'Shutdown time unknown\n'},'Найди время shutdown')
    for model in (Model(lambda q:answer(q,'Выключение в 08:00','S')),
                  Model(lambda q:{k:v for k,v in answer(q).items() if k in ('question_id','observations','contradictions')}),
                  Model(lambda q:answer(q,'Выключение в 08:00'))):
        job=pipe.ResearchJob(reg,model).run(spec)
        assert job['status']=='partial'
        assert job['questions'][0]['status']!='answered'


def test_correct_temporal_anchor_and_preliminary_label(tmp_path):
    reg,space,spec=workspace(tmp_path,{'event.log':'2026-12-05 shutdown at 08:00\n'},'Найди время shutdown 5 декабря 2026 года')
    job=pipe.ResearchJob(reg,Model(lambda q:answer(q,'Выключение в 08:00'))).run(spec)
    assert job['status']=='completed' and job['questions'][0]['status']=='answered'
    assert 'Предварительный вывод модели' in job['answer'] and 'не подтверждены' in job['answer']


def test_date_window_and_undated_context(tmp_path):
    reg,space,spec=workspace(tmp_path,{'event.log':'2026-01-03 shutdown at 10:00\n05.12.2026 shutdown at 08:00\nshutdown at 20:00\n'},'Найди shutdown за 4–5 декабря 2026 года')
    assert (spec.date_start,spec.date_end)==('2026-12-04','2026-12-05')
    rows,counts=read(reg,space,spec)
    items=rows['q1']; assert counts['out_of_period_records']==1
    assert '08:00' in items[0]['text'] and items[0]['period_match']
    assert all('10:00' not in e['text'] for e in items)
    undated=next(e for e in items if '20:00' in e['text']);assert not undated['period_match']


def test_undated_record_cannot_complete_dated_question(tmp_path):
    reg,space,spec=workspace(tmp_path,{'event.log':'shutdown at 08:00\n'},'Найди время shutdown 5 декабря 2026 года')
    job=pipe.ResearchJob(reg,Model(lambda q:answer(q,'Выключение в 08:00'))).run(spec)
    assert job['status']=='partial' and job['questions'][0]['assessment']['status']=='hypothesis'


def test_content_beyond_old_prefix_and_explicit_limit(tmp_path):
    reg,space,spec=workspace(tmp_path,{'event.log':('irrelevant\n'*24000)+'unique_marker shutdown at 08:00\n'},'Найди unique_marker')
    rows,counts=read(reg,space,spec)
    assert rows['q1'] and 'unique_marker' in rows['q1'][0]['text'] and counts['files_reached_eof']==1
    reader=core.EvidenceReader(space);reader.index();rows,counts=pipe.retrieve(reader,spec.questions,lambda:None,bytes_limit=4096)
    assert not rows['q1'] and counts['files_partial']==1 and counts['unread_bytes']>0


def test_bilingual_technical_terms(tmp_path):
    reg,space,spec=workspace(tmp_path,{'data.log':'GET /api/items returned next_cursor\n'},'Найди способ пагинации каталога и источник данных карточек товара')
    rows,_=read(reg,space,spec)
    assert {'pagination','endpoint'}==set(rows) and all(v for v in rows.values())
    model=Model(lambda q:answer(q,'Параметр next_cursor' if q['question_id']=='pagination' else 'Маршрут /api/items'))
    result=pipe.ResearchJob(reg,model).run(spec)
    assert result['status']=='completed'


def test_har_network_projection_has_route_not_secrets(tmp_path):
    data={'log':{'entries':[{'request':{'url':'https://PRIVATE_SENTINEL.test/api/items/PRIVATE_SENTINEL?page=PRIVATE_SENTINEL&token=PRIVATE_SENTINEL','method':'GET','headers':[{'name':'Authorization','value':'PRIVATE_SENTINEL'}]},'response':{'status':200,'content':{'mimeType':'application/json','text':'PRIVATE_SENTINEL'}}}]}}
    reg,space,spec=workspace(tmp_path,{'network.har':json.dumps(data)},'Исследуй HAR: маршруты API')
    rows,_=read(reg,space,spec);body=rows['network'][0]['text']
    assert 'Route: /api/items/{segment}' in body and 'Query names: page' in body
    assert 'PRIVATE_SENTINEL' not in json.dumps(rows)
    assert rows['network'][0]['coordinate_kind']=='har_entry'
    job=pipe.ResearchJob(reg,Model(lambda q:answer(q,'Маршрут /api/items/{segment}'))).run(spec)
    assert job['status']=='completed'


@pytest.mark.parametrize('name,value',[
    ('data.json','{"event":"shutdown","access_token":"PRIVATE_SENTINEL","nested":{"name":"Authorization","value":"PRIVATE_SENTINEL"}}'),
    ('data.jsonl','{"event":"shutdown","refreshToken":"PRIVATE_SENTINEL"}\n'),
    ('data.xml','<Event><Message>shutdown</Message><Data Name="AccessToken">PRIVATE_SENTINEL</Data><PrivateKey>PRIVATE_SENTINEL</PrivateKey></Event>'),
    ('data.csv','event,access_token\nshutdown,PRIVATE_SENTINEL\n'),
    ('data.log','shutdown\naccess_token:\nPRIVATE_SENTINEL\n'),
])
def test_structured_redaction(tmp_path,name,value):
    reg,space,spec=workspace(tmp_path,{name:value},'Найди shutdown')
    rows,_=read(reg,space,spec)
    assert rows['q1'] and 'PRIVATE_SENTINEL' not in json.dumps(rows)
    job=pipe.ResearchJob(reg,Model(lambda q:answer(q,'Обнаружена запись shutdown'))).run(spec)
    assert 'PRIVATE_SENTINEL' not in json.dumps(job)


def test_malformed_json_and_xml_dtd_not_exposed(tmp_path):
    reg,space,spec=workspace(tmp_path,{'bad.json':'{"event":"shutdown", "access_token":"PRIVATE_SENTINEL"',
        'bad.xml':'<!DOCTYPE foo [<!ENTITY x "PRIVATE_SENTINEL">]><foo>shutdown &x;</foo>'},'Найди shutdown')
    rows,c=read(reg,space,spec);assert not rows['q1'] and c['read_failures']==2


def test_one_bounded_followup_and_no_model_profile(tmp_path):
    reg,space,spec=workspace(tmp_path,{'a.log':'shutdown record without cause\n','b.log':'root_marker source of shutdown?\n'.replace('shutdown','event')},'Найди shutdown')
    def reply(q):
        if any('root_marker' in x['text'] for x in q['evidence']):
            return answer(q,'Есть источник root_marker',status='hypothesis')
        return answer(q,'Недостаточно данных',status='unknown',terms=('root_marker','root_marker','access_token'))
    model=Model(reply);job=pipe.ResearchJob(reg,model).run(spec)
    assert len(model.calls)==2 and len([e for e in job['events'] if e.get('phase')=='followup'])==1
    assert job['coverage']['total_bytes_read']<=pipe.MAX_CORPUS_BYTES and job['status']=='partial'
    assert any('root_marker' in e['text'] for e in job['evidence'])
    extract=pipe.resolve_task('Поиск без ИИ: shutdown',space.id,'chat',[])
    m=Model(lambda q:pytest.fail('No model expected'));result=pipe.ResearchJob(reg,m).run(extract)
    assert not m.calls and result['answer_origin']=='deterministic_extract' and result['evidence'] and result['status']=='partial'


def test_adaptive_budget_and_transport_error(tmp_path):
    reg,space,spec=workspace(tmp_path,{'data.log':'shutdown at 08:00\n'},'Найди shutdown')
    model=Model(lambda q:answer(q,'Обнаружено выключение в 08:00'))
    pipe.ResearchJob(reg,model).run(spec)
    _,payload,seconds=model.calls[0];assert seconds>16 and payload['options']['num_predict']>100
    class Unavailable:
        def call(self,*args):raise RuntimeError('synthetic HTTP error')
    job=pipe.ResearchJob(reg,Unavailable()).run(spec)
    assert job['status']=='partial' and job['evidence']


def test_ui_strings_not_corrupted():
    import agent_app as app
    assert 'История исследований' in app.HTML and 'Результат задания' in app.HTML and 'Поиск без ИИ:' in app.HTML
    assert not re.search(r'\?{3,}|\ufffd',app.HTML)


def test_extra_invented_path_and_seconds_are_not_answers():
    packet=[{'id':'E1','text':'GET /api/items at 08:00:00','period_match':True}]
    q=pipe.Question('endpoint','Какой маршрут?',('api',))
    for value in ('Маршруты /api/items и /api/unknown','Маршрут /api/items в 08:00:59'):
        raw=json.dumps(answer({'question_id':q.id,'evidence':packet},value),ensure_ascii=False)
        obs,contradictions,assessment,terms=pipe.validate_answer(q,raw,packet)
        assert obs and assessment['status']=='hypothesis'
