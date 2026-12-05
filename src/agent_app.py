"""Local Agent: local WebView2 UI, no external web server or remote assets."""
import argparse, base64, hashlib, json, os, re, subprocess, sys, tempfile, threading, time, uuid
from pathlib import Path
from types import SimpleNamespace
from dataclasses import asdict
import agent_core as core
import research_pipeline as pipeline
import storage
import updater
import actor
VERSION='0.4.1'
ROOT=Path(__file__).resolve().parents[2]
DATA=ROOT/'data'
DEFAULTS={'workspace':'','model':core.MODEL,'context':8192,'think':False,'har':'','repo':'RNGBoom/LocalAgent','mode':'chat','motion':True,'theme':'dark'}

def load(p,default):
    try: return json.loads(p.read_text(encoding='utf-8'))
    except FileNotFoundError: return default

def history_context(messages):
    out=[]; remaining=3200
    for m in reversed(messages[-8:]):
        if m.get('role') not in ('user','assistant'): continue
        s=m.get('content','')[:min(1200,remaining)]
        if not s: break
        out.insert(0,{'role':m['role'],'content':s}); remaining-=len(s)
        if remaining<=0: break
    return out

class Backend:
    def __init__(self, data=DATA, root=ROOT, runner=core.run):
        self.data=Path(data).resolve(); self.root=Path(root).resolve(); self.data.mkdir(parents=True,exist_ok=True)
        self.store=storage.LocalStore(self.data)
        settings,self.chats,workspaces=self.store.state()
        self.settings={**DEFAULTS,**settings}
        self.lock=threading.RLock(); self.cancel=threading.Event(); self.busy=False; self.update_busy=False; self.events=[]; self.activity={}; self.run_id=None; self.active=self.settings.get('active_chat'); self.window=None; self.runner=runner; self.release=None; self.restart=False; self.ui_ready=False
        self.actor_lab={"status":"idle"};self.actor_lab_active=None;self.actor_lab_cancel=threading.Event()
        self.registry=core.Registry(self.data,workspaces); self.task_runner=None; self.chat_transport=None; self.event_base=0
        self.migrate_workspaces()
    def migrate_workspaces(self):
        # Old chats are preserved; never turn a historical workspace path into an automatic file grant.
        if any('workspace_id' not in c for c in self.chats):
            backup=self.data/'migration-0.3.3';backup.mkdir(exist_ok=True)
            for n in ('settings.json','chats.json'):
                src=self.data/n; dst=backup/n
                if src.exists() and not dst.exists():updater.atomic_bytes(dst,src.read_bytes())
        default_model=str(self.settings.get('model') or core.MODEL); ctx=self.settings.get('context',8192)
        if ctx not in (4096,8192,16384,32768): ctx=8192
        for c in self.chats:
            if c.get('workspace_id') not in self.registry.items:
                path=str(c.get('workspace') or '')
                label='Импортированные · '+(Path(path).name or 'Диалоги') if path else 'Импортированные диалоги'
                # Preserve separation by exact historical path, including different drives with the same basename.
                imports=self.settings.setdefault('workspace_imports',{})
                wid=imports.get(path)
                if wid not in self.registry.items:
                    wid=self.registry.create(label[:100],[],default_model,ctx,bool(self.settings.get('think')),mode='chat').id; imports[path]=wid
                c['workspace_id']=wid
        if not self.registry.items:
            self.registry.create('Личное',[],default_model,ctx,bool(self.settings.get('think')),mode='chat')
        c=next((x for x in self.chats if x['id']==self.active),None)
        self.wid=c['workspace_id'] if c else self.settings.get('active_workspace')
        if self.wid not in self.registry.items: self.wid=next(iter(self.registry.items))
        if not c:
            self.active=next((x['id'] for x in self.chats if x['workspace_id']==self.wid),None)
        if not self.active:self.new_chat()
        else:self.save()
        self.recover_interrupted()
    def recover_interrupted(self):
        self.store.interrupt_running()
        changed=False
        for chat in self.chats:
            messages=chat['messages']
            if not messages or messages[-1].get('role')!='user' or not messages[-1].get('job_id'):
                continue
            job=self.store.get_job(chat['workspace_id'],messages[-1]['job_id'])
            if job and (job.get('task_spec') or {}).get('chat_id')==chat['id']:
                messages.append(self.job_message(job))
                changed=True
        if changed:self.save()
    def workspace(self):return self.registry.get(self.wid)
    def effective(self):
        w=self.workspace()
        return {**self.settings,'model':w.model,'context':w.context,'think':w.think,'mode':'agent' if w.mode=='research' else 'chat'}
    def save(self,queued=None):
        self.settings['active_chat']=self.active; self.settings['active_workspace']=self.wid
        self.store.put_state(self.settings,self.chats,self.registry.snapshot(),queued)

    def restore_state(self):
        settings,self.chats,workspaces=self.store.state()
        self.settings={**DEFAULTS,**settings}
        self.registry=core.Registry(self.data,workspaces)
        self.wid=settings['active_workspace']
        self.active=settings['active_chat']
        self.task_runner=self.chat_transport=None

    @staticmethod
    def job_message(job):
        keys=('evidence','citation_status','status','coverage','answer_origin','completion_reason','questions','task_spec')
        return {**{k:job[k] for k in keys if k in job},'role':'assistant','job_id':job['id'],
                'content':job.get('answer') or job.get('completion_reason') or 'Отчёт ещё не сформирован.',
                'metrics':job.get('metrics',[]),'elapsed':job.get('elapsed_seconds',0)}
    def current(self):return next(c for c in self.chats if c['id']==self.active and c['workspace_id']==self.wid)
    def new_chat(self):
        self.active=uuid.uuid4().hex; w=self.workspace()
        self.chats.insert(0,{'id':self.active,'title':'Новый чат','messages':[],'workspace_id':w.id,'workspace':w.grants[0].path if w.grants else ''}); self.save()
    def switch_workspace(self,wid):
        self.registry.get(wid); self.wid=wid; self.active=next((c['id'] for c in self.chats if c['workspace_id']==wid),None)
        if not self.active:self.new_chat()
        else:self.save()
    def validate_paths(self,paths):
        if not isinstance(paths,list) or len(paths)>16: raise ValueError('Укажите до 16 локальных путей')
        for path in paths:
            if not isinstance(path,str) or not path.strip():raise ValueError('Некорректный путь')
            target=core.canonical_local_path(Path(path))
            if target.is_relative_to(self.root) or self.root.is_relative_to(target): raise PermissionError('Доступ к каталогу самого приложения запрещён')
        return paths
    def state(self):
        with self.lock:
            return {'version':VERSION,'settings':self.effective(),'workspaces':[asdict(w) for w in self.registry.items.values()],'active_workspace':self.wid,'preset':core.DIAGNOSTIC_TASK,'trust_mode':(self.root/'release-public-key.hex').is_file(),'preview':os.environ.get('LA_DEV_PREVIEW')=='1','runtime_ready':(self.root/'runtime.json').exists(),'chats':[{'id':c['id'],'title':c['title'],'count':len(c['messages'])} for c in self.chats if c['workspace_id']==self.wid], 'active':self.active,'messages':list(self.current()['messages']),'busy':self.busy,'update_busy':self.update_busy,'activity':list(self.activity.get(self.active,self.current().get('activity',[]))), 'offset':self.event_base+len(self.events),'run_id':self.run_id}
    def emit(self,event):
        with self.lock:
            event={**event,'time':time.strftime('%H:%M:%S'),'run_id':self.run_id}
            self.events.append(event)
            if len(self.events)>12000:
                del self.events[:2000]; self.event_base+=2000
            # Keep activity compact; full answer is persisted separately, not repeated in event history.
            if event['type'] not in ('delta','release','update_status','updated','update_error'):
                activity=self.activity.setdefault(self.active,[])
                activity.append({k:v for k,v in event.items() if k!='message'})
                del activity[:-300]
    def poll(self,offset=0):
        with self.lock:
            cursor=int(offset)
            end=self.event_base+len(self.events)
            return {'events':self.events[max(0,cursor-self.event_base):], 'offset':end,
                    'gap':cursor<self.event_base or cursor>end,'busy':self.busy,'update_busy':self.update_busy}
    def ready(self):
        self.ui_ready=True
        # Called after UI has rendered. Record successful startup for update diagnostics.
        updater.atomic_json(self.data/'startup-ok.json',{'version':VERSION,'time':time.time(),'token':os.environ.get('LA_START_TOKEN')});
        if os.name=='nt' and not getattr(self,'_shortcut_scheduled',False):
            self._shortcut_scheduled=True
            threading.Thread(target=self._auto_shortcut,daemon=True).start()
        return True
    def action(self,name,p=None):
        try:
            with self.lock:
                try:
                    return {'ok':True,'value':self._action(name,p or {})}
                except (OSError,storage.sqlite3.Error):
                    if not self.busy and name in ('send','retry','edit','new','select','rename','delete',
                                                  'settings','workspace_create','workspace_grants','workspace_select','workspace_rename'):
                        self.restore_state()
                    raise
        except Exception as e: return {'ok':False,'error':str(e)}
    def _action(self,name,p):
        if name=='actor_demo_state':return self.actor_lab.copy()
        if name=='actor_demo_cancel':
            if self.actor_lab.get('status')!='running':return self.actor_lab.copy()
            self.actor_lab_cancel.set()
            if self.actor_lab_active:
                actor.Actor(self.root).cancel(*self.actor_lab_active)
            return {'status':'running','cancel_requested':True}
        if name=='actor_demo':
            if self.busy or self.update_busy or self.restart:raise ValueError('Сначала завершите текущую операцию')
            if p.get('confirm') is not True:raise PermissionError('Подтвердите запуск локального стенда')
            limited=p.get('rate_limit',False)
            if type(limited) is not bool:raise ValueError('Некорректный сценарий')
            self.actor_lab_cancel.clear();self.actor_lab_active=None;self.actor_lab={'status':'running','rate_limit':limited};self.update_busy=True
            def registered(profile,jid):
                with self.lock:
                    self.actor_lab_active=(profile,jid)
                    if self.actor_lab_cancel.is_set():actor.Actor(self.root).cancel(profile,jid)
            def run_lab():
                try:
                    summary=actor.demo(self.root,rate_limit=limited,on_submit=registered)
                except Exception as e:
                    summary={'status':'failed','gaps':['Стенд не завершён: '+type(e).__name__]}
                with self.lock:
                    self.actor_lab=summary;self.actor_lab_active=None;self.update_busy=False
                    self.emit({'type':'actor_demo_done','status':summary.get('status','failed')})
            threading.Thread(target=run_lab,daemon=True).start();return self.actor_lab.copy()
        if name=='stop':
            self.cancel.set()
            if self.task_runner:self.task_runner.stop()
            if self.chat_transport:self.chat_transport.abort()
            return True
        if name in ('install_update','local_update','rollback','check_updates') and updater.trust_key(self.root) is None:
            raise PermissionError('Обновления требуют независимого доверенного ключа. Для Preview используйте отдельную установку.')
        if name=='prepare_runtime':
            if os.environ.get('LA_DEV_PREVIEW')!='1':raise PermissionError('Установка среды разрешена только в режиме Preview')
            if self.busy or self.update_busy or self.restart:raise ValueError('Сначала завершите текущую операцию')
            if p.get('confirm') is not True:raise PermissionError('Необходимо подтвердить установку компонентов')
            self.update_busy=True
            def install_runtime():
                try:
                    prepare_runtime(self.root,lambda t:self.emit({'type':'update_status','text':t}))
                    self.restart=True;self.emit({'type':'updated','version':VERSION})
                except Exception as e:self.emit({'type':'update_error','error':str(e)[:800]})
                finally:
                    with self.lock:self.update_busy=False
            threading.Thread(target=install_runtime,daemon=True).start();return True
        if name=='check_updates':
            if self.busy or self.update_busy: raise ValueError('Сначала завершите текущую операцию')
            repo=self.settings['repo']; self.release=None; self.update_busy=True
            def job():
                try:
                    r=updater.get_release(repo)
                    with self.lock: self.release=r
                    self.emit({'type':'release','version':r['version'],'size':r['size'],'new':updater.version_key(r['version'])>updater.version_key(VERSION)})
                except Exception as e: self.emit({'type':'update_error','error':str(e)})
                finally:
                    with self.lock: self.update_busy=False
            threading.Thread(target=job,daemon=True).start(); return True
        if name=='install_update':
            if self.busy or self.update_busy: raise ValueError('Сначала завершите текущую операцию')
            r=self.release
            if not r or updater.version_key(r['version'])<=updater.version_key(VERSION): raise ValueError('Нет нового проверенного релиза')
            self.update_busy=True
            def job():
                try:
                    self.emit({'type':'update_status','text':'Скачивание и проверка SHA-256…'})
                    with tempfile.TemporaryDirectory() as d:
                        f=Path(d)/'update.zip'; f.write_bytes(updater.download_release(r)); v=updater.install_archive(self.root,f,VERSION)
                    self.restart=True; self.emit({'type':'updated','version':v})
                except Exception as e: self.emit({'type':'update_error','error':str(e)})
                finally:
                    with self.lock: self.update_busy=False
            threading.Thread(target=job,daemon=True).start(); return True
        if name=='local_update':
            if self.busy or self.update_busy or self.restart: raise ValueError('Сначала завершите текущую операцию')
            if not self.window: raise ValueError('Нет окна приложения')
            import webview
            dialog_type=webview.FileDialog.OPEN if hasattr(webview,'FileDialog') else webview.OPEN_DIALOG
            picked=self.window.create_file_dialog(dialog_type,allow_multiple=False,file_types=('Local Agent (*.zip)',))
            if not picked: return False
            self.update_busy=True
            def job():
                try:
                    self.emit({'type':'update_status','text':'Проверка локального архива…'})
                    v=updater.install_archive(self.root,Path(picked[0]),VERSION)
                    self.restart=True; self.emit({'type':'updated','version':v})
                except Exception as e: self.emit({'type':'update_error','error':str(e)})
                finally:
                    with self.lock: self.update_busy=False
            threading.Thread(target=job,daemon=True).start(); return True
        if name=='rollback':
            if self.busy or self.update_busy: raise ValueError('Сначала завершите текущую операцию')
            versions=sorted((x.name for x in (self.root/'versions').iterdir() if x.is_dir() and updater.VERSION_RE.fullmatch(x.name) and updater.version_key(x.name)<updater.version_key(VERSION) and (x/'agent_app.py').is_file()),key=updater.version_key,reverse=True)
            if not versions: raise ValueError('Нет предыдущей версии')
            updater.verify_installed(self.root,versions[0],require_signature=True); (self.root/'pending-update.json').unlink(missing_ok=True); updater.atomic_json(self.root/'current.json',{'version':versions[0]}); self.restart=True; self.emit({'type':'updated','version':versions[0]}); return True
        if name=='restart':
            if self.busy or self.update_busy or not self.restart: raise ValueError('Перезапуск пока недоступен')
            self.save()
            if self.window: threading.Timer(.3,self.window.destroy).start()
            return True
        if name in ('open_reports','open_legacy_reports'):
            path=self.data/'reports' if name=='open_legacy_reports' else self.registry.data_path(self.wid)/('jobs' if self.workspace().mode=='research' else 'reports'); path.mkdir(parents=True,exist_ok=True)
            if os.name=='nt': os.startfile(str(path))
            return str(path)
        if name=='shortcut':
            if self.busy or self.update_busy:raise ValueError('Сначала завершите текущую операцию')
            return self.make_shortcut()
        if name=='jobs_list':
            out=self.store.list_jobs(self.wid)
            discovered={j['id'] for j in out}
            for f in (self.registry.data_path(self.wid)/'jobs').glob('*/job.json'):
                try:
                    j=load(f,{})
                    if j.get('workspace_id')==self.wid and j.get('id') not in discovered:
                        legacy={k:j.get(k) for k in ('id','title','status','created_at','citation_status')}
                        if legacy['status']=='running':legacy['status']='interrupted'
                        out.append(legacy)
                except (OSError,ValueError):continue
            return sorted(out,key=lambda j:j.get('created_at') or '',reverse=True)[:100]
        if name=='get_job':
            jid=p.get('id','')
            if not isinstance(jid,str) or not re.fullmatch('[a-f0-9]{32}',jid):raise ValueError('Неверный ID задания')
            j=self.store.get_job(self.wid,jid)
            if not j:
                j=load(self.registry.data_path(self.wid)/'jobs'/jid/'job.json',None)
                if j and j.get('status')=='running':j={**j,'status':'interrupted'}
            if not j or j.get('workspace_id')!=self.wid:raise PermissionError('Задание не принадлежит пространству')
            return j
        request_id=p.get('request_id') if name in ('send','retry','edit') else None
        if request_id is not None:
            if not isinstance(request_id,str) or not re.fullmatch('[a-f0-9]{32}',request_id):
                raise ValueError('Неверный ID отправки')
            if any(m.get('request_id')==request_id for m in self.current()['messages']):
                return self.state()
        if self.busy or self.update_busy or self.restart: raise ValueError('Дождитесь окончания текущей операции')
        if name=='workspace_check_path':
            path=p.get('path');self.validate_paths([path]);g=self.registry.checked_grants([path])[0];return {'path':g.path,'kind':g.kind}
        if name=='workspace_create':
            paths=self.validate_paths(p.get('paths',[])); w=self.registry.create(p['name'],paths,self.effective()['model'],self.effective()['context'],self.effective()['think'],p.get('mode','research')); self.switch_workspace(w.id)
        elif name=='workspace_select': self.switch_workspace(p['id'])
        elif name=='workspace_grants':
            self.registry.replace_grants(self.wid,self.validate_paths(p['paths']))
            self.save()
        elif name=='workspace_rename':
            w=self.workspace(); self.registry.configure(w.id,p['name'],w.model,w.context,w.think)
            self.save()
        elif name=='pick_folder' or name=='pick_file':
            if not self.window: raise ValueError('Нет окна приложения')
            import webview
            typ=(webview.FileDialog.FOLDER if name=='pick_folder' else webview.FileDialog.OPEN) if hasattr(webview,'FileDialog') else (webview.FOLDER_DIALOG if name=='pick_folder' else webview.OPEN_DIALOG)
            result=self.window.create_file_dialog(typ,allow_multiple=False); return result[0] if result else None
        elif name=='new': self.new_chat()
        elif name=='select':
            if not any(c['id']==p['id'] and c['workspace_id']==self.wid for c in self.chats): raise ValueError('Чат не найден')
            self.active=p['id']; self.save()
        elif name=='rename':
            title=str(p.get('title','')).strip()[:100]
            if not title: raise ValueError('Введите название')
            next(c for c in self.chats if c['id']==p['id'] and c['workspace_id']==self.wid)['title']=title; self.save()
        elif name=='delete':
            if not any(c['id']==p['id'] and c['workspace_id']==self.wid for c in self.chats): raise PermissionError('Чат не принадлежит пространству')
            self.chats=[c for c in self.chats if c['id']!=p['id']]; self.activity.pop(p['id'],None)
            if self.active==p['id']:
                self.active=next((c['id'] for c in self.chats if c['workspace_id']==self.wid),None)
                if not self.active:self.new_chat()
            self.save()
        elif name=='settings':
            cfg={**self.effective(),**{k:p[k] for k in ('model','context','think','repo','theme','motion') if k in p}}
            if type(cfg['context']) is not int or cfg['context'] not in (4096,8192,16384,32768):raise ValueError('Неподдерживаемый размер контекста')
            if cfg['repo'] and not updater.REPO_RE.fullmatch(cfg['repo']):raise ValueError('Репозиторий: owner/name')
            if cfg['theme'] not in ('dark','light','system') or type(cfg['motion']) is not bool:raise ValueError('Некорректная тема')
            w=self.workspace(); self.registry.configure(w.id,p.get('name',w.name),cfg['model'],cfg['context'],cfg['think'])
            for k in ('theme','motion','repo'):self.settings[k]=cfg[k]
            self.release=None; self.save()
        elif name in ('send','retry','edit'):
            c=self.current(); ms=list(c['messages'])
            previous_reply=None
            if name=='send': text=str(p.get('text','')).strip()
            else:
                i=int(p['index'])
                if not 0<=i<len(ms) or ms[i]['role']!='user': raise ValueError('Сообщение не найдено')
                text=ms[i]['content'] if name=='retry' else str(p.get('text','')).strip()
                if name=='retry' and i+1<len(ms):previous_reply=ms[i+1]
                ms=ms[:i]
            if not text or len(text)>8000: raise ValueError('Введите сообщение до 8000 символов')
            cfg=self.effective(); w=self.workspace(); cfg['workspace_id']=w.id
            queued=None
            turn={'role':'user','content':text,'request_id':request_id or uuid.uuid4().hex}
            if w.mode=='research':
                if not w.grants: raise PermissionError('Нет разрешённых источников')
                # Validate immutable grant identities again before each run.
                for g in w.grants:
                    self.validate_paths([g.path]); core.Reader(w).root(g)
                cfg['task_spec']=pipeline.resolve_task(text,w.id,c['id'],ms,operation=name,previous_reply=previous_reply)
                self.task_runner=pipeline.ResearchJob(self.registry,save=self.store.put_job)
                turn['job_id']=cfg['job_id']=uuid.uuid4().hex
                queued={'id':cfg['job_id'],'workspace_id':w.id,'title':' '.join(cfg['task_spec'].goal.split())[:85],
                        'status':'queued','created_at':time.strftime('%Y-%m-%dT%H:%M:%S%z'),'task_spec':asdict(cfg['task_spec'])}
            else: self.chat_transport=core.Ollama()
            prior=history_context(ms); c['messages']=ms+[turn]
            if c['title']=='Новый чат': c['title']='Диагностика питания · 4–5 декабря' if text==core.DIAGNOSTIC_TASK else ' '.join(text.split())[:55]
            self.save(queued); self.busy=True; self.cancel.clear(); self.run_id=uuid.uuid4().hex; self.activity[self.active]=[]
            threading.Thread(target=self.work,args=(cfg,text,prior,c['id']),daemon=True).start()
        else: raise ValueError('Неизвестное действие')
        return self.state()
    def work(self,cfg,text,prior,cid):
        live=''; thinking=''
        def event(e):
            nonlocal live,thinking
            if e['type']=='delta':
                if e['channel']=='content': live+=e['text']
                else: thinking+=e['text']
            elif e['type']=='model_done' and e.get('calls'): live=''
            self.emit(e)
        try:
            opts=SimpleNamespace(model=cfg['model'],context=cfg['context'],think=cfg['think'],max_calls=12)
            if cfg['mode']=='agent':
                def research_event(e):
                    if e['type']=='tool_done':
                        event({**e,'type':'tool','result':{'path':e.get('path'),'error':e.get('error'),'evidence_ids':e.get('evidence_ids'),'matches_count':e.get('count'),'scanned_chars':e.get('scanned_chars'),'eof':e.get('eof'),'cached':e.get('cached')},'seconds':e.get('seconds',0)})
                    elif e['type']=='report':event({'type':'report','name':Path(e['path']).name})
                    elif e['type']=='model':event({**e,'think':e.get('think',cfg['think'])})
                    else:event(e)
                result=self.task_runner.run(cfg['task_spec'],research_event,job_id=cfg['job_id'])
            else:
                self.emit({'type':'phase','text':'Обычный чат · без инструментов'})
                extra={'transport':lambda payload:self.chat_transport.call(payload,event,self.cancel.is_set,time.monotonic()+900)} if self.runner is core.run else {}
                result=self.runner(None,text,opts,history=prior,on_event=event,cancel=self.cancel.is_set,**extra)
        except Exception as e:
            result={'answer':'','error':str(e),'metrics':[],'events':[],'elapsed_seconds':0}
            if cfg['mode']=='agent':
                try:
                    self.store.interrupt_running()
                    saved=self.store.get_job(cfg['workspace_id'],cfg['job_id'])
                    if saved:result={**saved,'error':str(e)}
                except (OSError,storage.sqlite3.Error):pass
        with self.lock:
            if self.cancel.is_set():result['error']='Остановлено пользователем'
            answer=result.get('answer') or live
            if result.get('error') and (cfg['mode']=='chat' or not result.get('answer')): answer+= ('\n\n' if answer else '')+'Остановка: '+result['error']
            msg={'role':'assistant','content':answer or 'Модель не вернула текст.', 'metrics':result.get('metrics',[]),'elapsed':result.get('elapsed_seconds',0)}
            if thinking: msg['thinking']=thinking
            if 'evidence' in result:msg.update(evidence=result['evidence'],citation_status=result.get('citation_status'),job_id=result.get('id'),status=result.get('status'),coverage=result.get('coverage'),answer_origin=result.get('answer_origin'),completion_reason=result.get('completion_reason'))
            if 'task_spec' in result:msg.update(task_spec=result['task_spec'],questions=result.get('questions',[]))
            if cfg['mode']=='agent' and result.get('id'):
                msg=self.job_message(result)
            c=next(c for c in self.chats if c['id']==cid); c['messages'].append(msg)
            try:
                c['activity']=list(self.activity.get(cid,[])); self.save()
            except Exception as e:
                c['messages'].pop()
                self.task_runner=None; self.chat_transport=None; self.busy=False
                self.emit({'type':'save_error','text':'Ответ не записан в чат. Проверьте раздел «Задания».','error':str(e)[:300]})
                return
            try:
                if cfg['mode']=='chat':
                    f=self.registry.data_path(cfg['workspace_id'])/'reports'/f'{time.strftime("%Y%m%d-%H%M%S")}-{uuid.uuid4().hex[:8]}.json'; updater.atomic_json(f,result); self.emit({'type':'report','name':f.name})
            except Exception as e: self.emit({'type':'phase','text':'Ошибка сохранения: '+str(e)})
            self.task_runner=None; self.chat_transport=None; self.busy=False; self.emit({'type':'done','message':msg,'error':result.get('error')})
    def _auto_shortcut(self):
        marker=self.data/'desktop-shortcuts-v1.json'
        try:
            if load(marker,{})=={'created':True}:return
            self.make_shortcut()
            updater.atomic_json(marker,{'created':True})
        except Exception as error:
            # Cosmetic setup failure must not block chat or signed-update acknowledgement.
            try:self.emit({'type':'phase','text':'Ярлык не создан автоматически. Повторите в настройках: '+str(error)[:250]})
            except Exception:pass

    def make_shortcut(self):
        if os.name!='nt': raise ValueError('Ярлык доступен только в Windows')
        icon=self.data/'LocalAgent.ico'; updater.atomic_bytes(icon,base64.b64decode(ICON))
        exe=Path(sys.executable); exe=exe.with_name('pythonw.exe') if exe.with_name('pythonw.exe').exists() else exe
        preview=os.environ.get('LA_DEV_PREVIEW')=='1'
        label='Local Agent '+VERSION+' Preview' if preview else 'Local Agent'
        env={**os.environ,'LA_EXE':str(exe),'LA_LAUNCHER':str(self.root/'launcher.py'),'LA_ICON':str(icon),'LA_ROOT':str(self.root),
             'LA_SHORTCUT_NAME':label,'LA_SHORTCUT_ID':hashlib.sha256(str(self.root).casefold().encode()).hexdigest()[:10]}
        # Never replace another installation's shortcut. Desktop and Start menu may
        # be redirected by Windows, so resolve both with the OS special folders.
        ps=r"""$ErrorActionPreference='Stop'
$s=New-Object -ComObject WScript.Shell
$argsText='-I -B "'+$env:LA_LAUNCHER+'" --guided'
foreach ($folder in @('DesktopDirectory','Programs')) {
  $dir=[Environment]::GetFolderPath($folder)
  if ([string]::IsNullOrWhiteSpace($dir) -or !(Test-Path -LiteralPath $dir -PathType Container)) {throw 'Shortcut directory unavailable'}
  $p=Join-Path $dir ($env:LA_SHORTCUT_NAME+'.lnk')
  if (Test-Path -LiteralPath $p) {
    $existing=$s.CreateShortcut($p)
    if ($existing.Arguments -ne $argsText -or $existing.WorkingDirectory -ne $env:LA_ROOT) {
      $p=Join-Path $dir ($env:LA_SHORTCUT_NAME+' '+$env:LA_SHORTCUT_ID+'.lnk')
      if (Test-Path -LiteralPath $p) {
        $existing=$s.CreateShortcut($p)
        if ($existing.Arguments -ne $argsText -or $existing.WorkingDirectory -ne $env:LA_ROOT) {throw 'Shortcut name already in use'}
      }
    }
  }
  $l=$s.CreateShortcut($p); $l.TargetPath=$env:LA_EXE; $l.Arguments=$argsText; $l.IconLocation=$env:LA_ICON+',0'; $l.WorkingDirectory=$env:LA_ROOT; $l.Save()
}
"""
        subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',ps],env=env,check=True,timeout=20,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),capture_output=True); return 'Ярлыки созданы на рабочем столе и в меню Пуск'
    def geometry(self,x,y,w,h):
        with self.lock:
            self.settings['geometry']=[int(x),int(y),int(w),int(h)]; self.save()


ICON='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'
HTML=__HTML__

# RUNTIME_COMPONENTS

def request_runtime():
    # The user authorizes installation before any network access.
    import tkinter as tk
    from tkinter import messagebox,ttk
    win=tk.Tk();win.withdraw()
    if not runtime_supported():win.destroy();raise RuntimeError('Автоматическая установка поддерживает Windows x64 CPython 3.13.')
    if not messagebox.askyesno('Local Agent','Не обнаружен pywebview. Создать собственную среду Python и установить проверенные компоненты из PyPI? Среда Argus не изменится.',parent=win):win.destroy();return False
    win.deiconify();win.title('Local Agent · Подготовка');win.geometry('480x145');win.resizable(False,False);win.protocol('WM_DELETE_WINDOW',lambda:None)
    var=tk.StringVar(value='Подготовка компонентов');ttk.Label(win,textvariable=var,wraplength=440).pack(padx=18,pady=20);bar=ttk.Progressbar(win,mode='indeterminate');bar.pack(fill='x',padx=20);bar.start(15)
    import queue
    q=queue.Queue();out=[]
    def work():
        try:prepare_runtime(ROOT,lambda t:q.put(('status',t)));q.put(('done',True))
        except Exception as e:q.put(('error',str(e)))
    def poll():
        try:
            while True:
                kind,v=q.get_nowait()
                if kind=='status':var.set(v)
                else:
                    if kind=='error':messagebox.showerror('Local Agent',v,parent=win)
                    out.append(kind=='done');win.destroy();return
        except queue.Empty:win.after(120,poll)
    threading.Thread(target=work,daemon=True).start();win.after(100,poll);win.mainloop();return bool(out and out[0])

def windows_icon(title, icon_file, dark=True):
    if os.name!='nt': return
    try:
        import ctypes
        from ctypes import wintypes
        user=ctypes.windll.user32
        user.FindWindowW.restype=wintypes.HWND; user.FindWindowW.argtypes=[wintypes.LPCWSTR,wintypes.LPCWSTR]
        user.LoadImageW.restype=wintypes.HANDLE; user.LoadImageW.argtypes=[wintypes.HINSTANCE,wintypes.LPCWSTR,wintypes.UINT,ctypes.c_int,ctypes.c_int,wintypes.UINT]
        user.SendMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]; user.SendMessageW.restype=ctypes.c_ssize_t
        user.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]; user.GetWindowThreadProcessId.restype=wintypes.DWORD
        hwnd=user.FindWindowW(None,title); pid=wintypes.DWORD()
        if hwnd: user.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        if hwnd and pid.value==os.getpid():
            # Native titlebar/border theming is best effort on supported Windows builds.
            try:
                dwm=ctypes.windll.dwmapi;enabled=ctypes.c_int(int(dark));dwm.DwmSetWindowAttribute(hwnd,20,ctypes.byref(enabled),ctypes.sizeof(enabled))
                color=ctypes.c_uint32(0x001c1714 if dark else 0x00fbf9f8)
                dwm.DwmSetWindowAttribute(hwnd,34,ctypes.byref(color),ctypes.sizeof(color))
                dwm.DwmSetWindowAttribute(hwnd,35,ctypes.byref(color),ctypes.sizeof(color))
            except Exception:pass
            for i,size in ((0,16),(1,32)):
                h=user.LoadImageW(None,str(icon_file),1,size,size,0x10)
                if h: user.SendMessageW(hwnd,0x80,i,h)
    except Exception:
        pass # Cosmetic only; a missing icon must never prevent startup.

class DesktopBridge:
    def __init__(self, backend):
        self._backend=backend

    def _local_document(self):
        window=self._backend.window
        if window is None or window.get_current_url() not in (None,'about:blank'):
            raise PermissionError('Вызов интерфейса доступен только из встроенной страницы')
        return self._backend

    def state(self): return self._local_document().state()
    def action(self,name,p=None): return self._local_document().action(name,p)
    def poll(self,offset=0): return self._local_document().poll(offset)
    def ready(self): return self._local_document().ready()

def main():
    if os.environ.get('LA_SUPERVISED')!='1':
        raise RuntimeError('Запускайте приложение через доверенный launcher.py или start.cmd.')
    try:import webview
    except ImportError:
        if os.environ.get('LA_DEV_PREVIEW')!='1':
            raise RuntimeError('Не найден pywebview в доверенной среде приложения.')
        if not request_runtime():raise RuntimeError('Для запуска нужен pywebview. Установка отменена.')
        updater.atomic_json(ROOT/'restart-request.json',{'token':os.environ.get('LA_START_TOKEN')})
        return
    preview=os.environ.get('LA_DEV_PREVIEW')=='1'
    b=Backend(); title='Local Agent | '+VERSION+(' Preview' if preview else '')
    DATA.mkdir(exist_ok=True); ico=DATA/'LocalAgent.ico'; ico.write_bytes(base64.b64decode(ICON))
    if os.name=='nt':
        import ctypes
        try: ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('RNGBoom.LocalAgent.Preview' if preview else 'RNGBoom.LocalAgent.Desktop')
        except Exception: pass
    webview.settings['ALLOW_FILE_URLS']=False
    webview.settings['ALLOW_DOWNLOADS']=False
    geom=b.settings.get('geometry',[])
    options={'width':1200,'height':820,'min_size':(620,480),'background_color':'#14171c' if b.settings.get('theme')!='light' else '#f8f9fb'}
    if isinstance(geom,list) and len(geom)==4 and all(isinstance(v,int) for v in geom):
        x,y,w,h=geom
        # Restore size; center the window instead of restoring coordinates outside a changed monitor arrangement.
        options.update(width=max(620,min(2200,w)),height=max(480,min(1500,h)))
    win=webview.create_window(title,html=HTML,js_api=DesktopBridge(b),**options); b.window=win
    def on_close():
        if b.busy or b.update_busy: return False
        try: b.geometry(win.x,win.y,win.width,win.height)
        except Exception: pass
        return True
    win.events.closing+=on_close
    win.events.shown+=lambda: windows_icon(title,ico,b.settings.get('theme')!='light')
    webview.start(gui='edgechromium' if os.name=='nt' else None,debug=False)
    if b.restart:
        try:
            updater.atomic_json(ROOT/'restart-request.json',{'token':os.environ.get('LA_START_TOKEN')})
        except Exception:
            # Keep the old selection if the new process could not even be started.
            updater.atomic_json(ROOT/'current.json',{'version':VERSION}); raise

def self_test():
    core.self_test()
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)
        def fake(ws,task,opts,history,on_event,cancel):
            on_event({'type':'model','iteration':1,'max':1,'think':True}); on_event({'type':'delta','channel':'thinking','text':'Проверка'}); on_event({'type':'delta','channel':'content','text':'Ответ'})
            m={'eval_count':4,'eval_duration':500000000,'prompt_eval_count':10}; on_event({'type':'model_done','metric':m,'seconds':.5,'calls':0}); return {'answer':'Ответ','metrics':[m],'events':[],'elapsed_seconds':.5,'error':None}
        b=Backend(p/'data',p,runner=fake); cid=b.active
        assert b.action('rename',{'id':cid,'title':'Проверка'})['ok']; assert b.action('send',{'text':'Привет'})['ok']
        deadline=time.monotonic()+3
        while b.busy and time.monotonic()<deadline: time.sleep(.01)
        assert not b.busy and b.current()['messages'][-1]['content']=='Ответ'
        assert b.current()['messages'][-1]['thinking']=='Проверка'; assert any(e['type']=='done' for e in b.poll()['events']); assert list((p/'data'/'workspaces'/b.wid/'reports').glob('*.json'))
        b2=Backend(p/'data',p,runner=fake); assert b2.active==cid and b2.current()['title']=='Проверка' and len(b2.current()['messages'])==2
        assert b2.action('new')['ok']; assert b2.action('select',{'id':cid})['ok']; assert b2.action('delete',{'id':cid})['ok']; assert len(b2.chats)==1
        assert not b2.action('settings',{'repo':'https://github.com/x/y'})['ok']; assert not b2.action('settings',{'context':-1})['ok']
        print('DESKTOP SELF-TEST PASS: stream events, thinking, report, history migration, chat CRUD, settings validation')

if __name__=='__main__':
    a=argparse.ArgumentParser(); a.add_argument('--self-test',action='store_true'); a.add_argument('--export-ui'); args=a.parse_args()
    if args.self_test: self_test()
    elif args.export_ui: Path(args.export_ui).write_text(HTML,encoding='utf-8')
    else:
        try: main()
        except Exception:
            # Visible diagnostics; leave previous versions available for a manual rollback.
            import traceback
            (ROOT/'startup-error.log').write_text(traceback.format_exc(),encoding='utf-8')
            raise
