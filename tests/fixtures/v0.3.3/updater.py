"""Explicit, versioned installs. No code is run by the updater."""
import hashlib, json, os, re, tempfile, shutil, urllib.request, urllib.error, zipfile, time, ssl
from pathlib import Path
VERSION_RE = re.compile(r'^\d+\.\d+\.\d+$')
REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
MAX_ARCHIVE=20*1024*1024
FILES={'agent_app.py','agent_core.py','updater.py'}

def version_key(s):
    if not VERSION_RE.fullmatch(s): raise ValueError('Некорректная версия')
    return tuple(map(int,s.split('.')))

def atomic_json(path, value):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.tmp-')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: json.dump(value,f,ensure_ascii=False,indent=2)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def install_archive(root,archive,current):
    root=Path(root); archive=Path(archive)
    if archive.stat().st_size>MAX_ARCHIVE: raise ValueError('Архив слишком большой')
    with zipfile.ZipFile(archive) as z:
        infos=z.infolist()
        if len(infos)>40 or sum(i.file_size for i in infos)>MAX_ARCHIVE: raise ValueError('Архив превышает лимит')
        names=z.namelist()
        if len(set(names))!=len(names): raise ValueError('Дублирующиеся записи')
        manifests=[n for n in names if re.fullmatch(r'LocalAgentApp/versions/\d+\.\d+\.\d+/manifest\.json',n)]
        if len(manifests)!=1: raise ValueError('Нужен официальный пакет LocalAgentApp с одним manifest.json')
        mf=manifests[0]; prefix=mf.rsplit('/',1)[0]+'/'; ver=prefix.rstrip('/').rsplit('/',1)[-1]
        if version_key(ver)<=version_key(current): raise ValueError('Обновление должно быть новее текущей версии')
        meta=json.loads(z.read(mf)); hashes=meta.get('sha256',{})
        if meta.get('version')!=ver or set(hashes)!=FILES: raise ValueError('Некорректный манифест')
        payload={}
        for name in sorted(FILES):
            b=z.read(prefix+name)
            if hashlib.sha256(b).hexdigest()!=hashes[name]: raise ValueError('Не совпала контрольная сумма: '+name)
            compile(b,name,'exec'); payload[name]=b
    target=root/'versions'/ver
    if target.exists(): raise ValueError('Версия уже установлена')
    target.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.install-',dir=target.parent))
    try:
        for name,b in payload.items(): (stage/name).write_bytes(b)
        (stage/'manifest.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
        stage.rename(target)
        atomic_json(root/'current.json',{'version':ver})
    finally:
        if stage.exists(): shutil.rmtree(stage)
    return ver

def fetch(req, timeout, limit, stage):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req,timeout=timeout) as r: return r.read(limit+1)
        except urllib.error.HTTPError as e:
            if e.code not in (500,502,503,504) or attempt==2:
                raise ValueError(f'{stage}: HTTP {e.code}. '+('Проверь, опубликован ли релиз и доступен ли репозиторий.' if e.code==404 else str(e.reason))) from e
        except (urllib.error.URLError,TimeoutError,ConnectionError,ssl.SSLError) as e:
            if attempt==2: raise ValueError(f'{stage}: сетевой сбой после 3 попыток: {e}') from e
        time.sleep(1+attempt)

def get_release(repo):
    if not REPO_RE.fullmatch(repo): raise ValueError('Укажи GitHub owner/repository')
    req=urllib.request.Request('https://api.github.com/repos/'+repo+'/releases/latest',headers={'Accept':'application/vnd.github+json','User-Agent':'LocalAgentApp'})
    raw=fetch(req,20,2*1024*1024,'Проверка релиза'); release=json.loads(raw)
    ver=release['tag_name'].removeprefix('v'); version_key(ver)
    expected='LocalAgentApp-'+ver+'.zip'
    for asset in release.get('assets',[]):
        if asset.get('name')==expected:
            digest=asset.get('digest') or ''
            url=asset.get('browser_download_url','')
            if not url.startswith('https://github.com/'+repo+'/releases/download/'): raise ValueError('Неожиданный URL релиза')
            if not re.fullmatch(r'sha256:[a-f0-9]{64}',digest): raise ValueError('У релиза отсутствует проверяемый SHA-256; установи архив вручную')
            return {'version':ver,'url':url,'digest':digest,'size':asset.get('size',0)}
    raise ValueError('Релиз не содержит '+expected+'. Найдены: '+(', '.join(str(x.get('name')) for x in release.get('assets',[])) or 'нет прикреплённых файлов'))

def download_release(release):
    if not 0<release['size']<=MAX_ARCHIVE: raise ValueError('Недопустимый размер обновления')
    b=fetch(release['url'],60,MAX_ARCHIVE,'Скачивание архива')
    if len(b)!=release['size'] or 'sha256:'+hashlib.sha256(b).hexdigest()!=release['digest']: raise ValueError('Неверная контрольная сумма архива')
    return b
