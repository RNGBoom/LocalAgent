"""Versioned installs: strict archives, TLS, optional pinned Ed25519 trust, staged activation."""
import base64, hashlib, json, os, re, tempfile, shutil, urllib.request, urllib.error, zipfile, time, ssl, stat
from urllib.parse import urlsplit
from pathlib import Path
from release_policy import (
    FILES, MAX_ARCHIVE, MAX_MANIFEST, PRODUCT, VERSION_RE, canonical_manifest, linked,
    parse_json, trust_key, verify_installed, verify_manifest, version_key,
)

REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
GITHUB_HOSTS={'github.com','api.github.com','release-assets.githubusercontent.com','objects.githubusercontent.com','github-releases.githubusercontent.com'}
PYPI_HOSTS={'pypi.org','files.pythonhosted.org'}

def atomic_bytes(path,value):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.tmp-')
    try:
        with os.fdopen(fd,'wb') as f:f.write(value);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def atomic_json(path,value):atomic_bytes(path,json.dumps(value,ensure_ascii=False,indent=2).encode('utf-8'))


def install_archive(root,archive,current):
    root=Path(root);archive=Path(archive)
    if parse_json((root/'current.json').read_bytes()) != {'version':current}:
        raise ValueError('Текущая версия изменилась. Обновление остановлено.')
    key=trust_key(root)
    if key is None:
        raise ValueError('Требуется независимо установленный ключ доверия Ed25519')
    if archive.stat().st_size>MAX_ARCHIVE:raise ValueError('Архив слишком большой')
    with zipfile.ZipFile(archive) as z:
        infos=z.infolist()
        if len(infos)>40 or sum(i.file_size for i in infos)>MAX_ARCHIVE:raise ValueError('Архив превышает лимит')
        names=z.namelist()
        if len({n.casefold() for n in names})!=len(names):raise ValueError('Дублирующиеся записи')
        for i in infos:
            n=i.filename; parts=n.split('/')
            if not n.startswith('LocalAgentApp/') or any(x in ('','.','..') or ':' in x or '\\' in x or x.rstrip(' .')!=x for x in parts) or i.flag_bits&1 or i.is_dir():raise ValueError('Недопустимый путь в архиве')
            mode=(i.external_attr>>16)&0o170000
            if mode not in (0,stat.S_IFREG):raise ValueError('Нерегулярный файл в архиве')
        manifests=[n for n in names if re.fullmatch(r'LocalAgentApp/versions/\d+\.\d+\.\d+/manifest\.json',n)]
        if len(manifests)!=1:raise ValueError('Нужен один манифест LocalAgentApp')
        mf=manifests[0];prefix=mf.rsplit('/',1)[0]+'/';ver=prefix.rstrip('/').rsplit('/',1)[-1]
        if version_key(ver)<=version_key(current):raise ValueError('Обновление должно быть новее текущей версии')
        allowed={mf,*(prefix+n for n in FILES),*('LocalAgentApp/'+n for n in ('README.md','current.json','start.cmd','launcher.py','install.cmd'))}
        if set(names)-allowed:raise ValueError('Лишние файлы в архиве')
        if z.getinfo(mf).file_size>MAX_MANIFEST:raise ValueError('Слишком большой манифест')
        meta=parse_json(z.read(mf));hashes=verify_manifest(meta,ver,key);payload={}
        for n in sorted(FILES):
            b=z.read(prefix+n)
            if hashlib.sha256(b).hexdigest()!=hashes[n]:raise ValueError('Не совпала контрольная сумма: '+n)
            compile(b,n,'exec');payload[n]=b
    target = root / 'versions' / ver
    activation = root / 'pending-update.json'
    pending = read_activation(root)
    transaction = {'previous': current, 'version': ver}
    target.parent.mkdir(parents=True, exist_ok=True)
    if linked(target.parent):
        raise PermissionError('Каталог versions является ссылкой')
    if pending and pending != transaction:
        raise ValueError('Другое обновление уже подготовлено')
    if target.exists() or target.is_symlink():
        installed = verify_installed(root, ver)
        if pending != transaction or installed != meta:
            raise ValueError('Версия уже существует или не соответствует подготовленной')
    else:
        stage = Path(tempfile.mkdtemp(prefix='.install-', dir=target.parent))
        try:
            for name, raw in payload.items():
                atomic_bytes(stage / name, raw)
            atomic_json(stage / 'manifest.json', meta)
            # Intent precedes publication. Either retry or startup can complete the transaction.
            atomic_json(activation, transaction)
            stage.rename(target)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    activate_prepared(root, transaction)
    return ver


def read_activation(root):
    path = Path(root) / 'pending-update.json'
    try:
        if linked(path) or path.stat().st_size > MAX_MANIFEST:
            raise ValueError('Некорректная запись обновления')
        state = parse_json(path.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(state, dict) or set(state) != {'previous', 'version'}:
        raise ValueError('Некорректная запись обновления')
    if version_key(state['version']) <= version_key(state['previous']):
        raise ValueError('Некорректная последовательность обновления')
    return state


def activate_prepared(root, transaction):
    root = Path(root)
    verify_installed(root, transaction['version'])
    if parse_json((root / 'current.json').read_bytes()) != {'version': transaction['previous']}:
        raise ValueError('Текущая версия изменилась перед активацией')
    atomic_json(root / 'current.json', {'version': transaction['version']})


def valid_url(url,hosts):
    p=urlsplit(url)
    if p.scheme!='https' or p.hostname not in hosts or p.username or p.password or p.port not in (None,443):raise ValueError('Недоверенный адрес скачивания')
    return url


class RedirectGuard(urllib.request.HTTPRedirectHandler):
    def __init__(self,hosts):self.hosts=hosts
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        valid_url(newurl,self.hosts)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def fetch(req,timeout,limit,stage,hosts=GITHUB_HOSTS):
    valid_url(req.full_url if isinstance(req,urllib.request.Request) else req,hosts)
    opener=urllib.request.build_opener(RedirectGuard(hosts),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    for attempt in range(3):
        try:
            with opener.open(req,timeout=timeout) as r:
                valid_url(r.geturl(),hosts);n=r.headers.get('Content-Length')
                if n and int(n)>limit:raise ValueError(stage+': превышен лимит загрузки')
                b=r.read(limit+1)
                if len(b)>limit:raise ValueError(stage+': превышен лимит загрузки')
                return b
        except urllib.error.HTTPError as e:
            if e.code not in (500,502,503,504) or attempt==2:raise ValueError(f'{stage}: HTTP {e.code}') from e
        except (urllib.error.URLError,TimeoutError,ConnectionError,ssl.SSLError) as e:
            if attempt==2:raise ValueError(f'{stage}: сетевой сбой после 3 попыток: {e}') from e
        time.sleep(1+attempt)


def get_release(repo):
    if not isinstance(repo,str) or not REPO_RE.fullmatch(repo) or any(x in ('.','..') for x in repo.split('/')):raise ValueError('Укажи GitHub owner/repository')
    req=urllib.request.Request('https://api.github.com/repos/'+repo+'/releases/latest',headers={'Accept':'application/vnd.github+json','User-Agent':'LocalAgentApp'})
    release=parse_json(fetch(req,20,2*1024*1024,'Проверка релиза'))
    if release.get('draft') or release.get('prerelease'):raise ValueError('Нестабильный релиз')
    tag=release['tag_name'];ver=tag.removeprefix('v');version_key(ver)
    expected='LocalAgentApp-'+ver+'.zip';matches=[x for x in release.get('assets',[]) if x.get('name')==expected and x.get('state','uploaded')=='uploaded']
    if len(matches)!=1:raise ValueError('Релиз не содержит единственный '+expected+'. Найдены: '+(', '.join(str(x.get('name')) for x in release.get('assets',[])) or 'нет прикреплённых файлов'))
    a=matches[0];digest=a.get('digest') or '';url=a.get('browser_download_url','')
    if url!='https://github.com/'+repo+'/releases/download/'+tag+'/'+expected:raise ValueError('Неожиданный URL релиза')
    if not re.fullmatch(r'sha256:[a-f0-9]{64}',digest):raise ValueError('Нет проверяемого SHA-256')
    return {'version':ver,'url':url,'digest':digest,'size':a.get('size',0)}


def download_release(release):
    if type(release['size']) is not int or not 0<release['size']<=MAX_ARCHIVE:raise ValueError('Недопустимый размер обновления')
    b=fetch(release['url'],60,MAX_ARCHIVE,'Скачивание архива')
    if len(b)!=release['size'] or 'sha256:'+hashlib.sha256(b).hexdigest()!=release['digest']:raise ValueError('Неверная контрольная сумма архива')
    return b
