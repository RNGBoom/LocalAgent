"""Independently provisioned launcher. The build inlines the shared release policy."""
import argparse
import os
import platform
import re
import secrets
import subprocess
import sys
import sysconfig
import time
import tempfile
from pathlib import Path
from release_policy import version_key, verify_installed, parse_json, linked

ROOT = Path(__file__).resolve().parent


def load(path, default=None):
    try:
        if linked(path) or path.stat().st_size > 16 * 1024:
            raise ValueError('Некорректный файл состояния запуска')
        return parse_json(path.read_bytes())
    except FileNotFoundError:
        return default


def atomic(p,v):
    fd,tmp=tempfile.mkstemp(dir=p.parent,prefix='.launch-')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:json.dump(v,f);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def lock(name='launcher.lock'):
    path=ROOT/name
    if path.exists() and linked(path):raise PermissionError('Недопустимый файл блокировки')
    f=path.open('a+b');f.seek(0,2)
    if f.tell()==0:f.write(b'0');f.flush()
    f.seek(0)
    if os.name=='nt':
        import msvcrt
        msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
    else:
        import fcntl
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
    return f


def supported_python():
    return (os.name == 'nt' and sys.implementation.name == 'cpython'
            and sys.version_info[:2] == (3, 13) and sys.maxsize > 2**32
            and platform.machine().lower() in ('amd64', 'x86_64')
            and not sysconfig.get_config_var('Py_GIL_DISABLED'))


def runtime_exe(channel):
    runtime=load(ROOT/'runtime.json',{}) or {}
    name=runtime.get('runtime','')
    if runtime.get('lock')!='win64-cp313-v2' or runtime.get('channel')!=channel or not re.fullmatch(r'py313-[a-f0-9]{12}',name):return None
    path=ROOT/'runtime'/name/'Scripts'/'python.exe'
    if path.is_file() and all(not linked(p) for p in (ROOT/'runtime',path.parents[1],path.parent,path)):
        return path
    return None


def executable(preview):
    # Explicit preview launches may have just provisioned a runtime before restart.
    exe=runtime_exe('preview') if preview and os.name=='nt' else None
    return str(exe) if exe else sys.executable


def initial_manifest():
    path=ROOT/'versions'/current_version()/'manifest.json'
    if linked(path) or path.stat().st_size>MAX_MANIFEST:raise ValueError('Некорректный манифест')
    return parse_json(path.read_bytes())


def setup_runtime_dialog(channel):
    import tkinter as tk
    from tkinter import messagebox,ttk
    import queue,threading
    w=tk.Tk();w.withdraw()
    if not messagebox.askyesno('Local Agent — первый запуск',
        'Создать отдельную среду Python для Local Agent? Будут загружены 13 фиксированных пакетов с PyPI (около 50 МБ), с проверкой SHA-256. Включены WebView2-обвязка, Ed25519 и Playwright. Argus и системная среда не изменятся.',parent=w):
        w.destroy();return False
    w.title('Local Agent — установка');w.geometry('510x155');w.resizable(False,False);w.deiconify();w.protocol('WM_DELETE_WINDOW',lambda:None)
    label=tk.StringVar(value='Подготовка');ttk.Label(w,textvariable=label,wraplength=460).pack(padx=18,pady=20);bar=ttk.Progressbar(w,mode='indeterminate');bar.pack(fill='x',padx=20);bar.start(12)
    q=queue.Queue();out=[]
    def work():
        try:prepare_runtime(ROOT,lambda x:q.put(('progress',x)),channel=channel);q.put(('done',True))
        except Exception as e:q.put(('error',str(e)[:800]))
    def poll():
        try:
            while True:
                kind,value=q.get_nowait()
                if kind=='progress':label.set(value)
                else:
                    if kind=='error':messagebox.showerror('Local Agent',value,parent=w)
                    out.append(kind=='done');w.destroy();return
        except queue.Empty:pass
        w.after(100,poll)
    threading.Thread(target=work,daemon=True).start();w.after(100,poll);w.mainloop();return bool(out and out[0])


def enroll_key(meta):
    from tkinter import Tk,filedialog,messagebox
    w=Tk();w.withdraw()
    try:
        if not messagebox.askokcancel('Local Agent — ключ доверия','Выберите публичный ключ Ed25519, полученный независимо от ZIP/GitHub-релиза. Сверьте его отпечаток с владельцем проекта. Никогда не выбирайте приватный ключ.',parent=w):return False
        filename=filedialog.askopenfilename(parent=w,title='Независимый публичный ключ',filetypes=[('Hex public key','*.hex'),('All files','*.*')])
        if not filename:return False
        p=Path(filename)
        if p.stat().st_size>100:raise ValueError('Ожидался публичный ключ в hex-формате')
        raw=p.read_text(encoding='ascii').strip()
        if not re.fullmatch('[a-fA-F0-9]{64}',raw):raise ValueError('Некорректный открытый ключ')
        key=bytes.fromhex(raw)
        verify_manifest(meta,current_version(),key)
        fp=hashlib.sha256(key).hexdigest()
        if not messagebox.askyesno('Сверка отпечатка','SHA-256 открытого ключа:\n'+fp+'\n\nПодтвердите совпадение с независимым источником.',parent=w):return False
        target=ROOT/'release-public-key.hex'
        # Never overwrite previously trusted identity.
        with target.open('x',encoding='ascii') as f:f.write(raw.lower()+'\n');f.flush();os.fsync(f.fileno())
        return True
    finally:w.destroy()


def guided_preview(meta):
    from tkinter import Tk,messagebox
    fingerprint=hashlib.sha256(canonical_manifest(meta)).hexdigest()
    marker=ROOT/'preview-consent.json'
    if load(marker,{})=={'manifest':fingerprint}:return True
    w=Tk();w.withdraw()
    try:
        accepted=messagebox.askyesno('Local Agent Preview','Этот ZIP не подписан. Запускайте только если самостоятельно проверили источник и доверяете архиву. Обновления из GitHub заблокированы до перехода на подписанную установку. Продолжить?',parent=w)
        if accepted:atomic(marker,{'manifest':fingerprint})
        return accepted
    finally:w.destroy()


def child_args(version, preview, selftest):
    code = "import runpy,sys; p=sys.argv.pop(1); sys.path.insert(0,p); runpy.run_module('agent_app',run_name='__main__')"
    args = [executable(preview), '-I', '-B', '-c', code, str(ROOT / 'versions' / version)]
    return args + (['--self-test'] if selftest else [])


def pending_update():
    pending = load(ROOT / 'pending-update.json')
    if pending is None:
        return None
    if not isinstance(pending, dict) or set(pending) != {'previous', 'version'}:
        raise ValueError('Некорректная запись обновления')
    if version_key(pending['previous']) >= version_key(pending['version']):
        raise ValueError('Некорректная последовательность обновления')
    return pending


def supervise(version, pending, preview, selftest=False):
    verify_installed(ROOT, version, require_signature=not preview)
    args = child_args(version, preview, selftest)
    if selftest:
        return subprocess.run(args, cwd=str(ROOT), timeout=30).returncode, True
    token = secrets.token_hex(16)
    env = {**os.environ, 'LA_SUPERVISED':'1', 'LA_START_TOKEN':token, 'LA_DEV_PREVIEW':str(int(preview))}
    marker = ROOT / 'data' / 'startup-ok.json'
    proc = subprocess.Popen(args, cwd=str(ROOT), env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    trial = bool(pending and pending['version'] == version)
    deadline = time.monotonic() + 120
    ready = False

    def acknowledged():
        state = load(marker, {}) or {}
        return state.get('version') == version and state.get('token') == token

    try:
        while proc.poll() is None:
            if not ready and acknowledged():
                ready = True
                if trial:
                    (ROOT / 'pending-update.json').unlink(missing_ok=True)
            if trial and not ready and time.monotonic() > deadline:
                break
            time.sleep(.25)
        if not ready and acknowledged():
            ready = True
            if trial:
                (ROOT / 'pending-update.json').unlink(missing_ok=True)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    return proc.returncode, ready


def current_version():
    selected = load(ROOT / 'current.json', {})
    if not isinstance(selected, dict) or set(selected) != {'version'}:
        raise ValueError('Некорректный указатель текущей версии')
    version_key(selected['version'])
    return selected['version']


def recover_prepared(version, pending):
    if not pending or pending['previous'] != version:
        return version
    target = ROOT / 'versions' / pending['version']
    if not target.exists() and not target.is_symlink():
        (ROOT / 'pending-update.json').unlink()
        return version
    try:
        verify_installed(ROOT, pending['version'])
    except (OSError, ValueError):
        (ROOT / 'startup-error.log').write_text('Подготовленная версия не прошла проверку. Сохранена текущая версия.', encoding='utf-8')
        (ROOT / 'pending-update.json').unlink()
        return version
    atomic(ROOT / 'current.json', {'version': pending['version']})
    return pending['version']


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--dev-preview', action='store_true')
    parser.add_argument('--guided',action='store_true')
    parser.add_argument('--actor',nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.guided and (args.dev_preview or args.actor is not None or args.self_test):raise ValueError('Несовместимые режимы запуска')
    if args.guided:
        if not supported_python():raise RuntimeError('Требуется Windows x64 CPython 3.13.')
        try:setup_handle=lock('setup.lock')
        except OSError:return 0
        with setup_handle:
            key=trust_key(ROOT)
            meta=initial_manifest() if key is None else None
            channel='signed' if key is not None or 'signature' in meta else 'preview'
            if channel=='preview':
                verify_installed(ROOT,current_version(),require_signature=False)
                if not guided_preview(meta):return 0
            exe=runtime_exe(channel)
            if not exe:
                # Trusted bootstrap; never import version modules to provision the verifier.
                if not setup_runtime_dialog(channel):return 0
                exe=runtime_exe(channel)
                if not exe:raise RuntimeError('Не найдена подготовленная среда')
            reenter=Path(sys.executable).resolve()!=exe.resolve()
            if not reenter and channel=='signed' and key is None and not enroll_key(meta):return 0
        if reenter:
            return subprocess.run([str(exe),'-I','-B',str(ROOT/'launcher.py'),'--guided'],cwd=str(ROOT)).returncode
        # Supervisor handles a corrupt trial version and signed rollback.
        args.dev_preview=channel=='preview' 
    elif os.name=='nt':
        exe=runtime_exe('preview' if args.dev_preview else 'signed')
        if exe and Path(sys.executable).resolve()!=exe.resolve():
            return subprocess.run([str(exe),'-I','-B',str(ROOT/'launcher.py'),*sys.argv[1:]],cwd=str(ROOT)).returncode
    if args.actor is not None:
        version=current_version();verify_installed(ROOT,version,require_signature=not args.dev_preview)
        code="import sys; p=sys.argv.pop(1); root=sys.argv.pop(1); sys.path.insert(0,p); import actor; sys.exit(actor.main(root,sys.argv[1:]))"
        return subprocess.run([sys.executable,'-I','-B','-c',code,str(ROOT/'versions'/version),str(ROOT),*args.actor],cwd=str(ROOT)).returncode
    if args.self_test:
        return supervise(current_version(), None, args.dev_preview, True)[0]
    if not supported_python():
        raise RuntimeError('Требуется Windows x64 CPython 3.13.')
    try:
        handle = lock()
    except OSError:
        return 0
    with handle:
        for _ in range(5):
            version = current_version()
            pending = pending_update()
            if pending and not args.dev_preview:
                version = recover_prepared(version, pending)
            try:
                code, ready = supervise(version, pending, args.dev_preview)
            except (OSError, ValueError):
                if not pending or pending['version'] != version:
                    raise
                code, ready = 1, False
            if pending and pending['version'] == version and not ready:
                previous = pending['previous']
                verify_installed(ROOT, previous, require_signature=not args.dev_preview)
                atomic(ROOT / 'current.json', {'version': previous})
                (ROOT / 'pending-update.json').unlink(missing_ok=True)
                (ROOT / 'startup-error.log').write_text('Пробная версия не запущена. Выполнен откат к '+previous, encoding='utf-8')
                continue
            request = ROOT / 'restart-request.json'
            restart = request.is_file()
            request.unlink(missing_ok=True)
            if restart or current_version() != version:
                continue
            return code
    raise RuntimeError('Слишком много перезапусков')


if __name__=='__main__':
    try:sys.exit(main())
    except Exception as e:
        import traceback
        (ROOT/'startup-error.log').write_text(traceback.format_exc(),encoding='utf-8')
        try:
            import tkinter as tk
            from tkinter import messagebox
            r=tk.Tk();r.withdraw();messagebox.showerror('Local Agent',str(e)+'\nstartup-error.log');r.destroy()
        except Exception:pass
        sys.exit(1)
