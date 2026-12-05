"""Local CLI delegation contract v1. Operator-owned profiles, isolated job state.
No network service, shell tool, model-issued grants or implicit access to desktop chats.
"""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

import agent_core as core
import browser_actor as browser
import research_pipeline as pipeline
import updater

VERSION='0.4.1'
ID=re.compile(r'[a-z][a-z0-9_-]{0,39}')
JOB=re.compile(r'[a-f0-9]{32}')
FINAL={'completed','partial','cancelled','failed','interrupted'}
EXIT={'completed':0,'partial':2,'cancelled':3,'failed':4,'interrupted':4,'denied':5}
MAX_STATE=16*1024*1024


@dataclass(frozen=True)
class TaskPolicy:
    grant_field: str
    default_seconds: int
    max_seconds: int
    extra_fields: frozenset


# Registry is code-owned, not supplied by the LLM or the submitted JSON.
TASK_REGISTRY={
    'research':TaskPolicy('workspace_id',120,300,frozenset()),
    'browser_catalog':TaskPolicy('start_url',60,180,frozenset({'max_pages','max_requests'})),
}


def checked_id(value, pattern):
    if not isinstance(value,str) or not pattern.fullmatch(value):raise ValueError('Некорректный идентификатор')
    return value


def read_json(path, limit=MAX_STATE):
    if updater.linked(path) or not path.is_file() or path.stat().st_size>limit:raise ValueError('Некорректный файл состояния')
    return updater.parse_json(path.read_bytes())


def safe_dir(path, create=False):
    if create:path.mkdir(exist_ok=True)
    if updater.linked(path) or not path.is_dir():raise PermissionError('Недопустимый каталог состояния')
    return path


@contextmanager
def job_lock(folder):
    path=folder/'run.lock'
    if path.exists() and updater.linked(path):raise PermissionError('Недопустимый lock')
    with path.open('a+b') as f:
        f.seek(0,2)
        if f.tell()==0:f.write(b'0');f.flush()
        f.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


class Actor:
    def __init__(self,root):
        self.root=Path(root).resolve()
        self.base=safe_dir(safe_dir(self.root/'data',True)/'actor-v1',True)

    def folder(self,name,create=False):
        return safe_dir(self.base/checked_id(name,ID),create)

    def init(self,name,sources,model,origin='',allow_model=False,confirm=False):
        """Owner command only; task JSON cannot invoke or modify this method."""
        if confirm is not True:raise PermissionError('Требуется явное подтверждение владельца профиля')
        if origin:browser.approved_url(origin)
        if not sources and not origin:raise ValueError('Укажите разрешённый источник или локальный стенд')
        if len(sources)>16:raise ValueError('Слишком много источников')
        for path in sources:
            p=core.canonical_local_path(Path(path))
            if p.is_relative_to(self.root) or self.root.is_relative_to(p):raise PermissionError('Каталог приложения не может быть источником')
        if not isinstance(model,str) or not 1<=len(model)<=160 or any(ord(c)<32 for c in model):raise ValueError('Некорректное имя модели')
        target=self.base/checked_id(name,ID)
        # Never overwrite an existing profile, even if it is empty.
        target.mkdir()
        try:
            reg=core.Registry(target)
            wid=reg.create(name,sources,model,8192,False).id if sources else ''
            safe_dir(target/'jobs',True)
            updater.atomic_json(target/'profile.json',{'schema':1,'profile':name,'workspace_id':wid,'start_url':origin,'model':model,'allow_model':bool(allow_model)})
        except BaseException:
            # Keep incomplete profile visible rather than recursively deleting any files.
            raise
        return {'profile':name,'workspace_id':wid,'browser_lab':bool(origin),'model_allowed':bool(allow_model)}

    def config(self,name):
        d=self.folder(name);c=read_json(d/'profile.json',16384)
        if c.get('schema')!=1 or c.get('profile')!=name:raise ValueError('Некорректный профиль')
        return d,c

    def path(self,name,jid):
        return safe_dir(safe_dir(self.folder(name)/'jobs')/checked_id(jid,JOB))

    def validate(self,task,c):
        if not isinstance(task,dict) or type(task.get('schema')) is not int or task['schema']!=1:
            raise ValueError('Ожидался JSON контракта actor v1')
        kind=task.get('kind');goal=task.get('goal');model=task.get('use_model',False)
        if not isinstance(kind,str) or kind not in TASK_REGISTRY or not isinstance(goal,str) or not 1<=len(goal.strip())<=2000 or type(model) is not bool:raise ValueError('Некорректное задание')
        policy=TASK_REGISTRY[kind]
        if set(task)-({'schema','kind','goal','use_model','seconds'}|policy.extra_fields):raise ValueError('Неизвестные поля задания')
        if c.get('disabled'):raise PermissionError('Временный профиль закрыт')
        if model and not c['allow_model']:raise PermissionError('Модель не разрешена владельцем профиля')
        if not c[policy.grant_field]:raise PermissionError('Профиль не содержит нужного разрешения')
        seconds=task.get('seconds',policy.default_seconds)
        pages=task.get('max_pages',4);reqs=task.get('max_requests',24)
        if type(seconds) is not int or not 10<=seconds<=policy.max_seconds:raise ValueError('Недопустимый бюджет времени')
        if type(pages) is not int or not 1<=pages<=browser.MAX_PAGES or type(reqs) is not int or not 1<=reqs<=browser.MAX_REQUESTS:raise ValueError('Недопустимый бюджет браузера')
        return {'schema':1,'kind':kind,'goal':goal.strip(),'use_model':model,'seconds':seconds,**({'max_pages':pages,'max_requests':reqs} if kind=='browser_catalog' else {})}

    def submit(self,name,task):
        d,c=self.config(name);task=self.validate(task,c)
        jid=uuid.uuid4().hex;folder=safe_dir(safe_dir(d/'jobs')/jid,True)
        updater.atomic_json(folder/'task.json',task)
        state={'schema':1,'profile':name,'job_id':jid,'status':'queued','kind':task['kind'],'created_at':time.strftime('%Y-%m-%dT%H:%M:%S%z')}
        updater.atomic_json(folder/'state.json',state)
        return state

    def status(self,name,jid):
        folder=self.path(name,jid);s=read_json(folder/'state.json',16384)
        if s['status'] not in FINAL and (folder/'cancel.json').exists():s['cancel_requested']=True
        return s

    def result(self,name,jid):
        folder=self.path(name,jid)
        if self.status(name,jid)['status'] not in FINAL:raise ValueError('Задание ещё не завершено')
        return read_json(folder/'result.json')

    def disable(self,name):
        with job_lock(self.base):
            d,c=self.config(name)
            updater.atomic_json(d/'profile.json',{**c,'disabled':True,'start_url':''})
        return {'profile':name,'disabled':True,'historical_results_retained':True}

    def brief(self,name,jid):
        r=self.result(name,jid)
        if r['kind']!='browser_catalog':raise ValueError('Краткий безопасный сетевой отчёт доступен только для Browser Lab')
        return {'profile':name,'job_id':jid,'markdown':browser.format_brief(r)}

    def cancel(self,name,jid):
        folder=self.path(name,jid);s=self.status(name,jid)
        if s['status'] in FINAL:return s
        updater.atomic_json(folder/'cancel.json',{'cancel':True})
        return {**s,'cancel_requested':True}

    def _finish(self,folder,state,result):
        if result.get('status') not in FINAL:raise ValueError('Некорректный конечный статус')
        result={'schema':1,'profile':state['profile'],'job_id':state['job_id'],'kind':state['kind'],**result}
        updater.atomic_json(folder/'result.json',result)
        final={**state,'status':result['status'],'finished_at':time.strftime('%Y-%m-%dT%H:%M:%S%z')}
        updater.atomic_json(folder/'state.json',final)
        return final

    def run(self,name,jid):
        """A fresh verified CLI process supervises a bounded worker. No rerun of interrupted work."""
        folder=self.path(name,jid);d,c=self.config(name)
        with job_lock(self.base), job_lock(folder):
            state=self.status(name,jid)
            if state['status'] in FINAL:return state
            if state['status']=='running':
                # A crash between publishing the result and status must not discard a completed result.
                saved=folder/'result.json'
                if saved.is_file():
                    result=read_json(saved)
                    if (result.get('profile'),result.get('job_id'),result.get('kind'))!=(name,jid,state['kind']):raise ValueError('Несогласованный результат')
                    return self._finish(folder,state,result)
                worker_saved=folder/'worker-result.json'
                if worker_saved.is_file():return self._finish(folder,state,read_json(worker_saved))
                # Acquiring the lock proves the former supervisor is gone, not that its child died.
                self.cancel(name,jid)
                partial=self._partial(folder,'interrupted','Предыдущий исполнитель прерван; создайте новое задание для повторного запуска')
                return self._finish(folder,state,partial)
            task=self.validate(read_json(folder/'task.json',16384),c)
            if (folder/'cancel.json').exists():return self._finish(folder,state,{'status':'cancelled','gaps':['Отменено до запуска'],'evidence':[]})
            state={**state,'status':'running'};updater.atomic_json(folder/'state.json',state)
            code="import sys; p=sys.argv.pop(1); sys.path.insert(0,p); import actor; actor.worker_main()"
            args=[sys.executable,'-I','-B','-c',code,str(Path(__file__).resolve().parent),str(self.root),name,jid]
            # Same-user local subprocess; no model-provided commands.
            with (folder/'worker.log').open('wb') as log:
                proc=subprocess.Popen(args,cwd=str(self.root),stdout=log,stderr=log,
                                      start_new_session=os.name!='nt',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                deadline=time.monotonic()+task['seconds']+8
                cancel_at=None
                try:
                    while proc.poll() is None:
                        if (folder/'cancel.json').exists() and cancel_at is None:cancel_at=time.monotonic()
                        if time.monotonic()>=deadline or cancel_at is not None and time.monotonic()-cancel_at>=4:break
                        time.sleep(.1)
                except KeyboardInterrupt:
                    self.cancel(name,jid);cancel_at=time.monotonic()
                finally:
                    if proc.poll() is None:
                        self.cancel(name,jid)
                        if os.name!='nt':
                            try:os.killpg(proc.pid,signal.SIGTERM)
                            except ProcessLookupError:pass
                        else:proc.terminate()
                        try:proc.wait(2)
                        except subprocess.TimeoutExpired:
                            if os.name!='nt':
                                try:os.killpg(proc.pid,signal.SIGKILL)
                                except ProcessLookupError:pass
                            else:proc.kill()
                            proc.wait()
                if proc.returncode==0 and (folder/'worker-result.json').is_file():
                    result=read_json(folder/'worker-result.json')
                else:
                    result=self._partial(folder,'cancelled' if cancel_at is not None else 'partial','Исполнитель остановлен или завершился с ошибкой')
            return self._finish(folder,state,result)

    @staticmethod
    def _partial(folder,status,reason):
        try:partial=read_json(folder/'checkpoint.json')
        except FileNotFoundError:partial={}
        return {'status':status,'evidence':partial.get('evidence',[]),'gaps':[reason],
                'checkpoint':{k:v for k,v in partial.items() if k!='evidence'}}

    def worker(self,name,jid):
        folder=self.path(name,jid);d,c=self.config(name);task=self.validate(read_json(folder/'task.json',16384),c)
        stopped=threading.Event()
        cancelled=lambda:(folder/'cancel.json').exists() or stopped.is_set()
        def save(data):updater.atomic_json(folder/'checkpoint.json',data)
        if task['kind']=='research':
            reg=core.Registry(d)
            spec=pipeline.resolve_task(('' if task['use_model'] else 'extract: ')+task['goal'],c['workspace_id'],jid,[])
            spec=replace(spec,max_seconds=task['seconds'],max_model_calls=6 if task['use_model'] else 0)
            runner=pipeline.ResearchJob(reg,save=lambda j:save({'evidence':j['evidence'],'questions':j['questions'],'coverage':j['coverage'],'status':j['status']}))
            def watch():
                while not stopped.wait(.1):
                    if cancelled():runner.stop();return
            threading.Thread(target=watch,daemon=True).start()
            try:
                job=runner.run(spec,job_id=jid)
                result={k:job[k] for k in ('status','answer','evidence','questions','coverage','metrics','citation_status','completion_reason')}
                result['gaps']=[q['title'] for q in job['questions'] if q['status']!='answered']
            finally:stopped.set()
        else:
            transport=core.Ollama() if task['use_model'] else None
            model_metrics=[]
            def choose(options,deadline):
                # Only integer choices among observed navigation candidates. No arbitrary URL or script.
                payload={'model':c['model'],'think':False,'format':'json','keep_alive':'45s','options':{'num_ctx':4096,'num_predict':48,'temperature':0},'messages':[
                    {'role':'system','content':'Выбери один вариант из предложенных. Верни только JSON {"choice": число}. Никаких иных действий.'},
                    {'role':'user','content':json.dumps({'goal':task['goal'],'options':options},ensure_ascii=False)}]}
                r=transport.call(payload,lambda e:None,cancelled,min(deadline,time.monotonic()+20))
                model_metrics.append({k:r.get(k) for k in ('prompt_eval_count','eval_count','eval_duration','total_duration','done_reason')})
                if r.get('done_reason')=='length' or r.get('message',{}).get('tool_calls'):return None
                obj=updater.parse_json(r['message']['content'])
                return obj.get('choice') if isinstance(obj,dict) and set(obj)=={'choice'} else None
            result=browser.inspect_catalog(c['start_url'],seconds=task['seconds'],max_pages=task['max_pages'],max_requests=task['max_requests'],cancelled=cancelled,checkpoint=lambda rows:save({'evidence':rows}),choose=choose if transport else None)
            result['model_metrics']=model_metrics
        updater.atomic_json(folder/'worker-result.json',result)


def worker_main():
    if len(sys.argv)!=4:raise SystemExit(4)
    Actor(Path(sys.argv[1])).worker(sys.argv[2],sys.argv[3])


def demo(root,rate_limit=False,on_submit=lambda profile,jid:None):
    actor=Actor(root);name='lab-'+uuid.uuid4().hex[:12]
    with browser.lab_site(rate_limit=rate_limit) as start:
        actor.init(name,[],core.MODEL,start,False,True)
        try:
            task=actor.submit(name,{'schema':1,'kind':'browser_catalog','goal':'Исследовать синтетический каталог и сетевые источники','seconds':45,'max_pages':4})
            on_submit(name,task['job_id'])
            state=actor.run(name,task['job_id'])
            result=actor.result(name,task['job_id'])
            return {**state,'coverage':result.get('coverage',{}),'observations':result.get('observations',{}),'gaps':result.get('gaps',[]),'stop_reason':result.get('stop_reason',''),'markdown':browser.format_brief(result)}
        finally:
            d,c=actor.config(name);updater.atomic_json(d/'profile.json',{**c,'disabled':True,'start_url':''})


def main(root,argv=None):
    p=argparse.ArgumentParser(prog='Local Agent actor');p.add_argument('--profile')
    sub=p.add_subparsers(dest='command',required=True)
    init=sub.add_parser('init');init.add_argument('--source',action='append',default=[]);init.add_argument('--start-url',default='');init.add_argument('--model',default=core.MODEL);init.add_argument('--allow-model',action='store_true');init.add_argument('--confirm',action='store_true')
    submit=sub.add_parser('submit');submit.add_argument('task',type=Path)
    for cmd in ('run','status','result','cancel','brief'):sub.add_parser(cmd).add_argument('job_id')
    sub.add_parser('disable')
    sub.add_parser('demo').add_argument('--rate-limit',action='store_true')
    a=p.parse_args(argv);actor=Actor(root)
    try:
        if a.command=='demo':result=demo(root,a.rate_limit)
        elif not a.profile:raise ValueError('Требуется --profile')
        elif a.command=='init':result=actor.init(a.profile,a.source,a.model,a.start_url,a.allow_model,a.confirm)
        elif a.command=='disable':result=actor.disable(a.profile)
        elif a.command=='submit':result=actor.submit(a.profile,read_json(a.task,16384))
        else:result=getattr(actor,a.command)(a.profile,a.job_id)
        print(json.dumps(result,ensure_ascii=True))
        return EXIT.get(result.get('status'),0) if a.command in ('run','demo') else 0
    except (OSError,ValueError,TypeError,KeyError) as e:
        print(json.dumps({'status':'denied' if isinstance(e,PermissionError) else 'failed','error':type(e).__name__},ensure_ascii=True))
        return 5 if isinstance(e,PermissionError) else 4
