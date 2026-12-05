"""Transactional local state and crash checkpoints. Legacy JSON remains an import/export format."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, position INTEGER NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(chat_id, position)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, chat_id TEXT, title TEXT NOT NULL,
    status TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_workspace_created ON jobs(workspace_id, created_at DESC);
CREATE TABLE IF NOT EXISTS evidence (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    id TEXT NOT NULL, ordinal INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(job_id,id)
);
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',',':'))


def read_legacy(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return default


class LocalStore:
    def __init__(self, data):
        self.data = Path(data)
        self.path = self.data/'state-v1.sqlite3'
        self.data.mkdir(parents=True, exist_ok=True)
        with self.open() as db:
            schema = db.execute('PRAGMA user_version').fetchone()[0]
            if schema not in (0,SCHEMA_VERSION):
                raise ValueError('Неподдерживаемая версия базы Local Agent')
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
            db.execute('PRAGMA user_version=1')
            if not self.get_meta(db,'imported',False):
                db.execute('BEGIN IMMEDIATE')
                if not self.get_meta(db,'imported',False):
                    self.write_state(db,read_legacy(self.data/'settings.json',{}),read_legacy(self.data/'chats.json',[]),
                                     read_legacy(self.data/'workspaces.json',{'schema':1,'workspaces':[]}))
                    self.set_meta(db,'imported',True)

    @contextmanager
    def open(self):
        with closing(sqlite3.connect(self.path,timeout=4)) as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db

    @staticmethod
    def get_meta(db,name,default):
        row=db.execute('SELECT payload FROM meta WHERE name=?',(name,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def set_meta(db,name,value):
        db.execute('INSERT INTO meta VALUES (?,?) ON CONFLICT(name) DO UPDATE SET payload=excluded.payload WHERE payload<>excluded.payload',
                   (name,encode(value)))

    def write_state(self,db,settings,chats,workspaces):
        self.set_meta(db,'settings',settings)
        self.set_meta(db,'workspaces',workspaces)
        existing={row[0] for row in db.execute('SELECT id FROM chats')}
        for index,chat in enumerate(chats):
            cid=chat['id']
            meta={k:v for k,v in chat.items() if k!='messages'}
            db.execute('INSERT INTO chats VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET position=excluded.position,payload=excluded.payload WHERE position<>excluded.position OR payload<>excluded.payload',
                       (cid,index,encode(meta)))
            existing.discard(cid)
            messages=chat.get('messages',[])
            db.execute('DELETE FROM messages WHERE chat_id=? AND position>=?',(cid,len(messages)))
            for position,message in enumerate(messages):
                value=message
                if message.get('task_spec') and message.get('job_id') and 'evidence' in message:
                    value={k:v for k,v in message.items() if k not in ('evidence','questions','coverage')}
                db.execute('INSERT INTO messages VALUES (?,?,?) ON CONFLICT(chat_id,position) DO UPDATE SET payload=excluded.payload WHERE payload<>excluded.payload',
                           (cid,position,encode(value)))
        db.executemany('DELETE FROM chats WHERE id=?',((cid,) for cid in existing))

    def put_state(self,settings,chats,workspaces,queued=None):
        with self.open() as db:
            if queued:
                self.write_job(db,queued)
            self.write_state(db,settings,chats,workspaces)

    def state(self):
        with self.open() as db:
            settings=self.get_meta(db,'settings',{})
            workspaces=self.get_meta(db,'workspaces',{'schema':1,'workspaces':[]})
            chats={cid:json.loads(payload) for cid,payload in
                   db.execute('SELECT id,payload FROM chats ORDER BY position')}
            for chat in chats.values():
                chat['messages']=[]
            for cid,payload in db.execute('SELECT chat_id,payload FROM messages ORDER BY chat_id,position'):
                message=json.loads(payload)
                wid=chats[cid].get('workspace_id')
                if message.get('role')=='assistant' and message.get('task_spec') and message.get('job_id') and wid:
                    job=self.read_job(db,wid,message['job_id'])
                    if job:
                        for name in ('evidence','questions','coverage'):
                            message[name]=job.get(name,{} if name=='coverage' else [])
                chats[cid]['messages'].append(message)
            return settings,list(chats.values()),workspaces

    def write_job(self,db,job):
        # Evidence rows are immutable within an attempt. Phase commits update small control state.
        data={k:v for k,v in job.items() if k!='evidence'}
        task=job.get('task_spec') or {}
        db.execute('''INSERT INTO jobs VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            status=excluded.status,payload=excluded.payload
            WHERE jobs.workspace_id=excluded.workspace_id AND jobs.chat_id IS excluded.chat_id''',
                   (job['id'],job['workspace_id'],task.get('chat_id'),job['title'],job['status'],
                    job['created_at'],encode(data)))
        identity=db.execute('SELECT workspace_id,chat_id FROM jobs WHERE id=?',(job['id'],)).fetchone()
        if identity != (job['workspace_id'],task.get('chat_id')):
            raise ValueError('Несогласованный идентификатор попытки')
        known={row[0] for row in db.execute('SELECT id FROM evidence WHERE job_id=?',(job['id'],))}
        db.executemany('INSERT INTO evidence VALUES (?,?,?,?)',
                       ((job['id'],row['id'],i,encode(row)) for i,row in enumerate(job.get('evidence',[]))
                        if row['id'] not in known))

    def put_job(self,job):
        with self.open() as db:
            self.write_job(db,job)

    def read_job(self,db,workspace_id,job_id):
        row=db.execute('SELECT payload FROM jobs WHERE workspace_id=? AND id=?',(workspace_id,job_id)).fetchone()
        if not row:
            return None
        job=json.loads(row[0])
        job['evidence']=[json.loads(r[0]) for r in db.execute(
            'SELECT payload FROM evidence WHERE job_id=? ORDER BY ordinal',(job_id,))]
        return job

    def get_job(self,workspace_id,job_id):
        with self.open() as db:
            return self.read_job(db,workspace_id,job_id)

    def list_jobs(self,workspace_id):
        with self.open() as db:
            return [{'id':r[0],'title':r[1],'status':r[2],'created_at':r[3]} for r in db.execute(
                'SELECT id,title,status,created_at FROM jobs WHERE workspace_id=? ORDER BY created_at DESC,id LIMIT 100',
                (workspace_id,))]

    def interrupt_running(self):
        with self.open() as db:
            for workspace_id,job_id in db.execute("SELECT workspace_id,id FROM jobs WHERE status IN ('queued','running')").fetchall():
                job=self.read_job(db,workspace_id,job_id)
                job['status']='interrupted'
                job['completion_reason']='Приложение было закрыто до завершения задания. Сохранены доступные результаты.'
                self.write_job(db,job)
