"""Explicitly approved, pinned dependency installation for Windows x64 CPython 3.13.
Every downloaded package is verified against a release-embedded SHA-256. No update
manifest or model can specify a package, URL, or command. One pinned legacy sdist
(proxy_tools) is built offline using pinned setuptools. The existing env is untouched.
"""
import hashlib, json, os, platform, re, shutil, subprocess, sys, sysconfig, tempfile, uuid, venv
from pathlib import Path
import updater
PACKAGES=(
 ('setuptools','80.9.0','setuptools-80.9.0-py3-none-any.whl','062d34222ad13e0cc312a4c02d73f059e86a4acbfbdea8f8f76b28c99f306922'),
 ('pywebview','6.2.1','pywebview-6.2.1-py3-none-any.whl','9d07275f53894ab4d5e2e0e996227193e7187dec276d9b624dccbce029216b46'),
 ('pythonnet','3.0.5','pythonnet-3.0.5-py3-none-any.whl','f6702d694d5d5b163c9f3f5cc34e0bed8d6857150237fae411fefb883a656d20'),
 ('clr-loader','0.2.7.post0','clr_loader-0.2.7.post0-py3-none-any.whl','e0b9fcc107d48347a4311a28ffe3ae78c4968edb216ffb6564cb03f7ace0bb47'),
 ('cffi','2.0.0','cffi-2.0.0-cp313-cp313-win_amd64.whl','19f705ada2530c1167abacb171925dd886168931e0a7b78f5bffcae5c6b5be75'),
 ('pycparser','2.22','pycparser-2.22-py3-none-any.whl','c3702b6d3dd8c7abc1afa565d7e63d53a1d0bd86cdc24edd75470f4de499cfcc'),
 ('bottle','0.13.4','bottle-0.13.4-py2.py3-none-any.whl','045684fbd2764eac9cdeb824861d1551d113e8b683d8d26e296898d3dd99a12e'),
 ('typing-extensions','4.15.0','typing_extensions-4.15.0-py3-none-any.whl','f0fa19c6845758ab08074a0cfa8b7aecb71c999ca73d62883bc25cc018c4e548'),
 ('cryptography','46.0.7','cryptography-46.0.7-cp311-abi3-win_amd64.whl','397655da831414d165029da9bc483bed2fe0e75dde6a1523ec2fe63f3c46046b'),
 ('playwright','1.57.0','playwright-1.57.0-py3-none-win_amd64.whl','6caefb08ed2c6f29d33b8088d05d09376946e49a73be19271c8cd5384b82b14c'),
 ('pyee','13.0.1','pyee-13.0.1-py3-none-any.whl','af2f8fede4171ef667dfded53f96e2ed0d6e6bd7ee3bb46437f77e3b57689228'),
 ('greenlet','3.5.1','greenlet-3.5.1-cp313-cp313-win_amd64.whl','110a1ca7b49b014b097f6078272c3f4ed31af45b254de5228b79adba879f6af9'),
 ('proxy-tools','0.1.0','proxy_tools-0.1.0.tar.gz','ccb3751f529c047e2d8a58440d86b205303cf0fe8146f784d1cbcd94f0a28010'),
)


def runtime_supported():return os.name=='nt' and sys.version_info[:2]==(3,13) and platform.machine().lower() in ('amd64','x86_64') and sys.maxsize>2**32 and not sysconfig.get_config_var('Py_GIL_DISABLED')


def package_download(spec,folder):
    name,ver,filename,digest=spec
    req=f'https://pypi.org/pypi/{name}/{ver}/json'
    data=updater.parse_json(updater.fetch(req,25,2*1024*1024,'Метаданные '+name,updater.PYPI_HOSTS))
    matches=[a for a in data.get('urls',[]) if a.get('filename')==filename and not a.get('yanked') and a.get('digests',{}).get('sha256')==digest]
    if len(matches)!=1:raise ValueError('Пакет не соответствует зафиксированной версии: '+name)
    a=matches[0];b=updater.fetch(a['url'],90,(48 if name=='playwright' else 10)*1024*1024,'Загрузка '+name,updater.PYPI_HOSTS)
    if hashlib.sha256(b).hexdigest()!=digest or len(b)!=a['size']:raise ValueError('Неверная контрольная сумма пакета '+name)
    path=folder/filename;path.write_bytes(b);return path


def prepare_runtime(root,emit=lambda s:None,channel="preview"):
    if channel not in ("preview","signed"):raise ValueError("Invalid runtime channel")
    if not runtime_supported():raise ValueError('Автоматический набор зависимостей пока рассчитан на Windows x64, CPython 3.13 (обычный GIL).')
    root=Path(root); parent=root/'runtime';parent.mkdir(exist_ok=True)
    if updater.linked(parent):raise PermissionError('Небезопасный каталог runtime')
    name='py313-'+uuid.uuid4().hex[:12];envdir=parent/name
    try:
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);paths=[]
            for i,spec in enumerate(PACKAGES,1):emit(f'Пакеты {i}/{len(PACKAGES)}: {spec[0]}');paths.append(package_download(spec,folder))
            emit('Создание независимой среды Python');venv.EnvBuilder(with_pip=True,system_site_packages=False).create(envdir)
            exe=envdir/'Scripts'/'python.exe'; env={k:v for k,v in os.environ.items() if not k.upper().startswith(('PIP_','PYTHON'))};env['PIP_CONFIG_FILE']=os.devnull
            def run(args):
                result=subprocess.run([str(exe),'-E','-s',*args],cwd=str(folder),env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),capture_output=True,timeout=240)
                if result.returncode:raise RuntimeError(result.stderr.decode(errors='replace')[-1600:] or 'Ошибка установки компонентов')
            common=['-m','pip','--isolated','--disable-pip-version-check','install','--no-index','--no-deps','--no-cache-dir','--require-hashes','--no-input','--no-build-isolation']
            for group in (list(zip(PACKAGES[:-1],paths[:-1])),[(PACKAGES[-1],paths[-1])]):
                lock=folder/'requirements.lock';lock.write_text('\n'.join(str(p.as_uri())+' --hash=sha256:'+spec[3] for spec,p in group),encoding='utf-8');emit('Установка проверенных компонентов');run(common+['-r',str(lock)])
            emit('Проверка зависимостей');run(['-m','pip','--disable-pip-version-check','check']);run(['-c','import webview, clr, bottle, proxy_tools, cryptography, playwright.sync_api; print("OK")'])
        updater.atomic_json(root/'runtime.json',{'runtime':name,'lock':'win64-cp313-v2','channel':channel});return name
    except BaseException:
        if envdir.exists():shutil.rmtree(envdir,ignore_errors=True)
        raise
