"""Run pytest-style functions with only their observed fixture/raises contracts.
The actual pytest suite and signature test require dependencies and are reported separately.
"""
import contextlib
import importlib
from pathlib import Path
import sys
import tempfile
import traceback
import types
import unittest
from unittest.mock import patch

copy = Path(sys.argv[1])
version = sys.argv[2] if len(sys.argv)>2 else '0.3.6'
sys.path[:0] = [str(copy / 'dist/LocalAgentApp/versions' / version), str(copy / 'tests')]

@contextlib.contextmanager
def raises(expected):
    try:
        yield
    except expected:
        return
    raise AssertionError(f'Expected {expected.__name__}')

sys.modules['pytest'] = types.SimpleNamespace(raises=raises)

class Monkeypatch:
    def __init__(self, stack):
        self.stack = stack

    def setattr(self, target, name, value):
        self.stack.enter_context(patch.object(target, name, value))

counts = {'pass': 0, 'fail': 0, 'skip': 0}
modules = ['test_integration']
if (copy/'tests/test_regression036.py').exists():
    modules.append('test_regression036')
modules.extend(p.stem for p in (copy/'tests').glob('test_*037*.py'))
for module in modules:
    for name, test in vars(importlib.import_module(module)).items():
        if not name.startswith('test_'):
            continue
        try:
            with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                available = {'tmp_path': Path(temp), 'monkeypatch': Monkeypatch(stack)}
                test(**{x: available[x] for x in test.__code__.co_varnames[:test.__code__.co_argcount]})
        except unittest.SkipTest as error:
            print('SKIP', name, str(error))
            counts['skip'] += 1
        except Exception:
            print('FAIL', name)
            traceback.print_exc(file=sys.stdout)
            counts['fail'] += 1
        else:
            print('PASS', name)
            counts['pass'] += 1
print(counts)
sys.exit(bool(counts['fail']))
