import ctypes
import os
import unittest
from types import SimpleNamespace

import agent_app as app
import agent_core as core
import pytest


def test_windows_short_path_alias(tmp_path):
    if os.name != 'nt':
        raise unittest.SkipTest('requires Windows path API')
    source = tmp_path / 'Long Synthetic Directory'
    source.mkdir()
    (source / 'evidence.txt').write_text('Synthetic observation', encoding='utf-8')
    buffer = ctypes.create_unicode_buffer(32768)
    count = ctypes.windll.kernel32.GetShortPathNameW(str(source), buffer, len(buffer))
    if not count or count >= len(buffer) or buffer.value.casefold() == str(source).casefold():
        raise unittest.SkipTest('volume does not provide an 8.3 alias')
    reg = core.Registry(tmp_path / 'data')
    space = reg.create('Research', [buffer.value], 'mock')
    with core.Reader(space).open(space.grants[0].id, 'evidence.txt') as stream:
        assert stream.read() == b'Synthetic observation'


def test_reader_rechecks_current_grants(tmp_path):
    source = tmp_path / 'records'
    source.mkdir()
    (source / 'evidence.txt').write_text('Synthetic observation', encoding='utf-8')
    registry = core.Registry(tmp_path / 'data')
    space = registry.create('Research', [str(source)], 'mock')
    reader = core.Reader(space, lambda: registry.get(space.id).grants)
    registry.replace_grants(space.id, [])
    with pytest.raises(PermissionError):
        reader.open(space.grants[0].id, 'evidence.txt')


def test_bridge_rejects_nonlocal_document(tmp_path):
    b=app.Backend(tmp_path/'data',tmp_path)
    bridge=app.DesktopBridge(b)
    b.window=SimpleNamespace(get_current_url=lambda:'https://example.test/')
    with pytest.raises(PermissionError):
        bridge.state()
    b.window=SimpleNamespace(get_current_url=lambda:'about:blank')
    assert bridge.state()['version']=='0.4.1'
