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


def lock():
    f=(ROOT/'launcher.lock').open('a+b');f.seek(0,2)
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


def executable(preview):
    if preview:
        runtime = load(ROOT / 'runtime.json', {}) or {}
        name = runtime.get('runtime', '')
        if re.fullmatch(r'py313-[a-f0-9]{12}', name):
            path = ROOT / 'runtime' / name / 'Scripts' / 'pythonw.exe'
            if path.is_file() and all(not linked(p) for p in (ROOT / 'runtime', path.parents[1], path.parent, path)):
                return str(path)
    # The signed channel uses the interpreter provisioned with the trusted launcher.
    return sys.executable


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
    args = parser.parse_args()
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
