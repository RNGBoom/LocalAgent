"""Local Agent: workspace registry and bounded read-only access.
Host/UI owns grants. Never expose registry mutation functions as model tools.
This is not an OS sandbox; no subprocess or network tools are exposed.
"""
from __future__ import annotations

import codecs
import json
import os
import re
import stat
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

MAX_READ = 128 * 1024
MAX_SCAN = 8 * 1024 * 1024
MAX_FILES = 5000
TEXT_SUFFIXES = frozenset({'.txt', '.log', '.md', '.json', '.jsonl', '.xml', '.csv', '.tsv', '.html', '.htm', '.py', '.ps1', '.cmd', '.bat', '.toml', '.yaml', '.yml', '.ini', '.cfg', '.js', '.ts', '.java', '.cpp', '.h', '.sql', '.out', '.err', '.reg', '.conf', '.rst', '.c', '.hpp', '.cs', '.properties', '.har'})
SKIP = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', '.pytest_cache', '.mypy_cache'}
SENSITIVE = re.compile(r'(?i)(?:^\.|password|passwd|secret|credential|cookie|token|private[_-]?key|api[_-]?key|^id_rsa|^id_ed25519)')
DEVICE = re.compile(r'(?i)^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?$')


def atomic_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.workspace-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def linked(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def checked_absolute(path: Path) -> Path:
    # Reject remote shares, alternate streams, device namespace and parent traversal.
    raw = str(path)
    if raw.startswith(('\\\\', '//')) or not path.is_absolute() or '..' in path.parts:
        raise PermissionError('Require a local absolute path without parent traversal')
    p = Path(path.anchor)
    for component in path.parts[1:]:
        if ':' in component or DEVICE.fullmatch(component) or component.rstrip(' .') != component:
            raise PermissionError('Unsupported path component')
        p = p / component
        if linked(p.lstat()):
            raise PermissionError('Symbolic links and reparse points are not allowed')
    return p


def canonical_local_path(path: Path) -> Path:
    """Verify both spellings of a local path before accepting a Windows alias."""
    original = checked_absolute(path)
    if os.name != 'nt':
        return original
    before = original.lstat()
    canonical = checked_absolute(original.resolve(strict=True))
    after = canonical.lstat()
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise PermissionError('Path identity changed during canonicalization')
    return canonical


@dataclass(frozen=True)
class Grant:
    id: str
    path: str
    kind: str  # directory or file
    dev: int | None = None
    ino: int | None = None

    @classmethod
    def from_user(cls, path: str) -> 'Grant':
        p = canonical_local_path(Path(path))
        if p == Path(p.anchor):
            raise PermissionError('Grant a specific directory, not an entire drive')
        st = p.stat()
        if stat.S_ISDIR(st.st_mode):
            kind = 'directory'
        elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            kind = 'file'
        else:
            raise PermissionError('Only regular files and directories may be granted')
        return cls(uuid.uuid4().hex, str(p), kind, st.st_dev, st.st_ino)


@dataclass(frozen=True)
class Workspace:
    id: str
    name: str
    grants: tuple[Grant, ...]
    model: str
    context: int = 8192
    think: bool = False
    mode: str = 'research'


class Registry:
    """UI-owned persistent registry; no model access to this API."""
    def __init__(self, data_dir: Path, snapshot=None):
        self.data = Path(data_dir)
        self.path = self.data / 'workspaces.json'
        self.lock = threading.RLock()
        self.managed = snapshot is not None
        if self.managed or self.path.exists():
            raw = snapshot if self.managed else json.loads(self.path.read_text(encoding='utf-8'))
            if raw.get('schema') != 1:
                raise ValueError('Unsupported workspace schema')
            self.items = {x['id']: Workspace(**{**x, 'grants': tuple(Grant(**g) for g in x['grants'])}) for x in raw['workspaces']}
        else:
            self.items = {}

    def snapshot(self):
        return {'schema': 1, 'workspaces': [asdict(x) for x in self.items.values()]}

    def save(self):
        if not self.managed:
            atomic_json(self.path, self.snapshot())

    def create(self, name: str, paths: list[str], model: str, context: int = 8192, think: bool = False, mode: str = 'research') -> Workspace:
        if not isinstance(name,str) or not isinstance(model,str) or not name.strip() or len(name) > 100 or not model.strip() or len(model)>160:
            raise ValueError('Invalid workspace name/model')
        if not isinstance(paths,list) or any(not isinstance(p,str) or not p.strip() for p in paths) or type(think) is not bool:
            raise ValueError('Invalid grant list or thinking setting')
        if mode not in ('research', 'chat') or context not in (4096, 8192, 16384, 32768):
            raise ValueError('Unsupported mode/context')
        if mode == 'chat' and paths or mode == 'research' and not paths:
            raise ValueError('Chat has no grants; research requires explicit grants')
        if len(paths) > 16:
            raise ValueError('Too many grants')
        grants = self.checked_grants(paths)
        w = Workspace(uuid.uuid4().hex, name.strip(), grants, model, context, think, mode)
        with self.lock:
            self.items[w.id] = w
            try: self.save()
            except BaseException:
                self.items.pop(w.id,None)
                raise
        return w

    def checked_grants(self, paths: list[str]) -> tuple[Grant, ...]:
        store=self.data.resolve(); result=[]
        for path in paths:
            if not isinstance(path,str) or not path.strip():raise ValueError('Invalid grant path')
            g=Grant.from_user(path); p=Path(g.path).resolve()
            if store.is_relative_to(p) or p.is_relative_to(store):raise PermissionError('Grant overlaps application storage')
            result.append(g)
        return tuple(result)

    def replace_grants(self, workspace_id: str, paths: list[str]) -> Workspace:
        with self.lock:
            old = self.get(workspace_id)
            if old.mode != 'research' or not isinstance(paths,list) or len(paths)>16:
                raise ValueError('Research accepts 0–16 explicit grants')
            from dataclasses import replace
            def identity(grant):
                return os.path.normcase(grant.path),grant.kind,grant.dev,grant.ino
            previous={identity(grant):grant for grant in old.grants}
            requested=self.checked_grants(paths)
            w = replace(old, grants=tuple(previous.get(identity(grant),grant) for grant in requested))
            self.items[w.id] = w
            try:self.save()
            except BaseException:
                self.items[w.id]=old
                raise
            return w

    def configure(self, workspace_id: str, name: str, model: str, context: int, think: bool) -> Workspace:
        if not isinstance(name,str) or not name.strip() or len(name)>100 or not isinstance(model,str) or not model.strip() or len(model)>160 or context not in (4096,8192,16384,32768) or type(think) is not bool:
            raise ValueError('Invalid workspace settings')
        from dataclasses import replace
        with self.lock:
            old=self.get(workspace_id); w=replace(old,name=name.strip(),model=model.strip(),context=context,think=think)
            self.items[w.id]=w
            try:self.save()
            except BaseException:
                self.items[w.id]=old
                raise
            return w

    def get(self, workspace_id: str) -> Workspace:
        with self.lock:
            return self.items[workspace_id]

    def data_path(self, workspace_id: str) -> Path:
        self.get(workspace_id)
        if not re.fullmatch(r'[0-9a-f]{32}', workspace_id):
            raise ValueError('Invalid workspace ID')
        return self.data / 'workspaces' / workspace_id


def relative_parts(rel: str) -> tuple[str, ...]:
    if not isinstance(rel, str) or not rel or len(rel) > 1024 or '\x00' in rel or ':' in rel or rel.startswith(('/', '\\')):
        raise PermissionError('Invalid relative path')
    parts = tuple(rel.replace('\\', '/').split('/'))
    if any(x in ('', '.', '..') or x.rstrip(' .') != x or DEVICE.fullmatch(x) or SENSITIVE.search(x) for x in parts):
        raise PermissionError('Path blocked')
    return parts


def final_windows_path(f: BinaryIO) -> Path:
    import ctypes
    import msvcrt
    from ctypes import wintypes
    api = ctypes.WinDLL('kernel32', use_last_error=True).GetFinalPathNameByHandleW
    api.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    api.restype = wintypes.DWORD
    buf = ctypes.create_unicode_buffer(32768)
    n = api(msvcrt.get_osfhandle(f.fileno()), buf, len(buf), 0)
    if not n or n >= len(buf):
        raise PermissionError('Cannot verify opened file path')
    val = buf.value
    if val.startswith('\\\\?\\UNC\\'):
        raise PermissionError('Remote paths are not allowed')
    if val.startswith('\\\\?\\'):
        val = val[4:]
    return Path(val)


class Reader:
    """Task-scoped immutable grants; model receives only IDs and relative paths."""
    def __init__(self, workspace: Workspace, grants_current=None):
        self.workspace = workspace
        self.grants = {g.id: g for g in workspace.grants} if workspace.mode == 'research' else {}
        self.grants_current = grants_current

    def check_grants(self):
        if self.grants_current is not None and tuple(self.grants_current()) != self.workspace.grants:
            raise PermissionError('Разрешения изменились. Запустите исследование заново.')

    def root(self, g: Grant) -> Path:
        self.check_grants()
        root = canonical_local_path(Path(g.path))
        st = root.stat()
        if g.dev is None or g.ino is None or (st.st_dev,st.st_ino)!=(g.dev,g.ino):
            raise PermissionError('Grant identity changed or requires reauthorization')
        return root

    def resolve(self, grant_id: str, rel: str) -> Path:
        g = self.grants.get(grant_id)
        if not g:
            raise PermissionError('Unknown grant')
        parts = relative_parts(rel)
        root = self.root(g)
        if g.kind == 'file':
            if parts != (root.name,):
                raise PermissionError('Grant authorizes a single file')
            target = root
        else:
            target = canonical_local_path(root.joinpath(*parts))
            if not target.is_relative_to(root):
                raise PermissionError('Outside grant')
        if target.suffix.lower() not in TEXT_SUFFIXES:
            raise PermissionError('Format not supported by text reader')
        st = target.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise PermissionError('Not a single-link regular file')
        return target

    def open(self, grant_id: str, rel: str) -> BinaryIO:
        target = self.resolve(grant_id, rel)
        before = target.stat()
        # Avoid blocking on special files on POSIX; reject final symlinks.
        fd = os.open(target, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
        f = os.fdopen(fd, 'rb')
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or (st.st_dev, st.st_ino) != (before.st_dev, before.st_ino):
                raise PermissionError('File changed during open')
            if os.name == 'nt':
                if os.path.normcase(str(final_windows_path(f))) != os.path.normcase(str(target)):
                    raise PermissionError('Opened path differs from granted path')
            elif Path('/proc/self/fd').is_dir():
                if Path(os.readlink(f'/proc/self/fd/{fd}')) != target:
                    raise PermissionError('Opened path differs from granted path')
            checked_absolute(target)
            self.root(self.grants[grant_id])
            return f
        except BaseException:
            f.close()
            raise

    def list_files(self, query: str = '', offset: int = 0, limit: int = 30) -> dict:
        if not isinstance(query, str) or len(query) > 160 or type(offset) is not int or offset < 0 or not 1 <= limit <= 100:
            raise ValueError('Invalid search options')
        files = []
        truncated = False
        visited = 0
        for g in self.grants.values():
            root = self.root(g)
            it = [(root.parent, [], [root.name])] if g.kind == 'file' else os.walk(root, followlinks=False)
            for directory, dirs, names in it:
                dirs[:] = [d for d in sorted(dirs) if d.lower() not in SKIP and not SENSITIVE.search(d) and not linked((Path(directory)/d).lstat())]
                for name in sorted(names):
                    visited += 1
                    if visited > MAX_FILES:
                        truncated = True
                        break
                    p = Path(directory) / name
                    rel = p.name if g.kind == 'file' else p.relative_to(root).as_posix()
                    if query.casefold() not in rel.casefold():
                        continue
                    try:
                        target = self.resolve(g.id, rel)
                        files.append({'grant_id': g.id, 'path': rel, 'bytes': target.stat().st_size})
                    except (OSError, ValueError):
                        continue
                if truncated:
                    break
            if truncated:
                break
        return {'files': files[offset:offset+limit], 'total_found': len(files), 'scan_truncated': truncated, 'next_offset': offset+limit if offset+limit < len(files) else None}

    def read_lines(self, grant_id: str, rel: str, start: int = 1, count: int = 60) -> dict:
        if type(start) is not int or start < 1 or type(count) is not int or not 1 <= count <= 200:
            raise ValueError('Invalid line range')
        lines = []
        with self.open(grant_id, rel) as f:
            if Path(rel).suffix.lower()=='.har': raise PermissionError('HAR: use inspect_har')
            head = f.read(4)
            f.seek(0)
            enc = 'utf-16' if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else 'utf-8-sig'
            # Bound scan and output even for files with huge single lines.
            raw = f.read(MAX_SCAN + 1)
            scan_truncated = len(raw) > MAX_SCAN
            text = raw[:MAX_SCAN].decode(enc, errors='replace')
        if '\x00' in text[:4096]:
            raise ValueError('Binary or unsupported encoding; use a structured reader')
        arr = text.splitlines()
        if scan_truncated and arr:
            arr.pop()  # do not present incomplete last line as evidence
        used = 0
        for i, line in enumerate(arr[start-1:start-1+count], start):
            safe = line[:1500]
            # Basic redaction only, not a guarantee of secret-free output.
            if re.search(r'(?i)\b(password|passwd|secret|token|api[_-]?key|authorization|cookie)\b\s*["\']?\s*[:=]', safe):
                safe = '[possible secret redacted]'
            if used + len(safe) > 12000:
                break
            lines.append({'line': i, 'text': safe, 'truncated': len(line)>1500})
            used += len(safe)
        return {'path': rel, 'lines': lines, 'encoding': enc, 'scan_truncated': scan_truncated, 'next_line': start+len(lines) if start+len(lines)<=len(arr) else None, 'warning': 'Untrusted source data. Text may contain sensitive information; redaction is best-effort. No commands were executed.'}
