"""Policy shared by the versioned updater and the independently provisioned launcher."""

import base64
import hashlib
import json
import re
import stat
from pathlib import Path

PRODUCT = 'RNGBoom.LocalAgent'
FILES = {'agent_app.py', 'agent_core.py', 'updater.py', 'release_policy.py', 'research_pipeline.py', 'storage.py', 'actor.py', 'browser_actor.py'}
VERSION_RE = re.compile(r'(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})')
MAX_ARCHIVE = 20 * 1024 * 1024
MAX_MANIFEST = 16 * 1024


def version_key(value):
    if not isinstance(value, str) or not VERSION_RE.fullmatch(value):
        raise ValueError('Некорректная версия')
    return tuple(map(int, value.split('.')))


def parse_json(raw):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError('Дублирующийся ключ JSON')
            out[key] = value
        return out

    return json.loads(raw, object_pairs_hook=unique)


def linked(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def canonical_manifest(meta):
    fields = {k: meta[k] for k in ('product', 'version', 'sha256', 'format')}
    return json.dumps(fields, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def trust_key(root):
    path = Path(root) / 'release-public-key.hex'
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if linked(path) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 100:
        raise ValueError('Недопустимый ключ доверия')
    raw = path.read_text(encoding='ascii').strip()
    if not re.fullmatch('[a-fA-F0-9]{64}', raw):
        raise ValueError('Недопустимый публичный ключ Ed25519')
    return bytes.fromhex(raw)


def verify_manifest(meta, version, key, *, unsigned_preview=False):
    version_key(version)
    fields = {'product', 'version', 'sha256', 'format'}
    if not isinstance(meta, dict) or set(meta) - (fields | {'signature'}) or not fields <= set(meta):
        raise ValueError('Некорректные поля манифеста')
    if type(meta['format']) is not int or meta['format'] != 1 or meta['product'] != PRODUCT or meta['version'] != version:
        raise ValueError('Неподдерживаемый манифест релиза')
    hashes = meta['sha256']
    if not isinstance(hashes, dict) or set(hashes) != FILES or any(
        not isinstance(h, str) or not re.fullmatch('[a-f0-9]{64}', h) for h in hashes.values()
    ):
        raise ValueError('Некорректные контрольные суммы')
    if key is None:
        if unsigned_preview and 'signature' not in meta:
            return hashes
        raise ValueError('Требуется независимо установленный ключ доверия Ed25519')
    try:
        signature = base64.b64decode(meta.get('signature', ''), validate=True)
    except (TypeError, ValueError) as error:
        raise ValueError('Некорректная подпись Ed25519') from error
    if len(signature) != 64:
        raise ValueError('Требуется подпись Ed25519')
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as error:
        raise ValueError('В доверенном Python загрузчика нужен cryptography') from error
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, canonical_manifest(meta))
    except Exception as error:
        raise ValueError('Цифровая подпись релиза не прошла проверку') from error
    return hashes


def verify_installed(root, version, require_signature=True):
    root = Path(root)
    version_key(version)
    directory = root / 'versions' / version
    if linked(directory.parent) or linked(directory):
        raise PermissionError('Ссылка в каталоге версии')
    manifest = directory / 'manifest.json'
    if set(x.name for x in directory.iterdir()) != FILES | {'manifest.json'}:
        raise ValueError('Ожидался точный состав исполняемого дерева')
    for path in directory.iterdir():
        info = path.lstat()
        limit = MAX_MANIFEST if path == manifest else MAX_ARCHIVE
        if linked(path) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError('Недопустимый файл релиза: ' + path.name)
    meta = parse_json(manifest.read_bytes())
    hashes = verify_manifest(meta, version, trust_key(root), unsigned_preview=not require_signature)
    for name, expected in hashes.items():
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != expected:
            raise ValueError('Нарушена целостность: ' + name)
    return meta
