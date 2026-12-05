import importlib.util
import json
from pathlib import Path
import shutil
from unittest.mock import patch
import pytest
import agent_app as app


def load_boot(root):
    spec=importlib.util.spec_from_file_location('install_boot',root/'launcher.py')
    boot=importlib.util.module_from_spec(spec);spec.loader.exec_module(boot);boot.ROOT=root;return boot


def source_root():return Path(app.__file__).resolve().parents[2]


def test_fresh_install_no_old_state_and_no_overwrite(tmp_path):
    source=tmp_path/'source';shutil.copytree(source_root(),source,ignore=shutil.ignore_patterns('data','runtime','__pycache__'))
    (source/'data').mkdir();(source/'data'/'private.txt').write_text('private')
    (source/'runtime').mkdir();(source/'runtime'/'private.txt').write_text('runtime')
    (source/'preview-consent.json').write_text('{}')
    parent=tmp_path/'programs';parent.mkdir();old=parent/'Local Agent';old.mkdir();(old/'keep').write_text('old')
    boot=load_boot(source);target=boot.install_fresh(source,parent)
    assert target.name=='Local Agent Preview 0.4.1'
    assert boot.verify_installed(target,'0.4.1',require_signature=False)
    assert not (target/'data').exists() and not (target/'runtime').exists() and not (target/'preview-consent.json').exists()
    assert (target/'install.cmd').is_file() and (old/'keep').read_text()=='old'
    with pytest.raises(FileExistsError):boot.install_fresh(source,parent)
    assert not list(parent.glob('.localagent-install-*'))


def test_tampered_source_leaves_no_install(tmp_path):
    source=tmp_path/'source';shutil.copytree(source_root(),source,ignore=shutil.ignore_patterns('data','runtime','__pycache__'))
    (source/'versions'/'0.4.1'/'actor.py').write_text('# tampered')
    parent=tmp_path/'programs';parent.mkdir();boot=load_boot(source)
    with pytest.raises(ValueError):boot.install_fresh(source,parent)
    assert not list(parent.iterdir())


def test_auto_shortcut_retries_and_marks_success(tmp_path):
    backend=app.Backend(tmp_path/'data',tmp_path)
    with patch.object(backend,'make_shortcut',side_effect=OSError('failure')):backend._auto_shortcut()
    marker=backend.data/'desktop-shortcuts-v1.json';assert not marker.exists()
    with patch.object(backend,'make_shortcut') as make:
        backend._auto_shortcut();backend._auto_shortcut();make.assert_called_once()
    assert json.loads(marker.read_text())=={'created':True}


def test_signed_fresh_install_keeps_trust_independent(tmp_path):
    import base64
    crypto=pytest.importorskip('cryptography.hazmat.primitives.asymmetric.ed25519')
    from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    source=tmp_path/'source';shutil.copytree(source_root(),source,ignore=shutil.ignore_patterns('data','runtime','__pycache__'))
    boot=load_boot(source);key=crypto.Ed25519PrivateKey.generate()
    manifest=source/'versions'/'0.4.1'/'manifest.json';meta=json.loads(manifest.read_text());meta['signature']=base64.b64encode(key.sign(boot.canonical_manifest(meta))).decode();manifest.write_text(json.dumps(meta))
    public=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()
    (source/'release-public-key.hex').write_text(public)
    parent=tmp_path/'programs';parent.mkdir();target=boot.install_fresh(source,parent)
    assert target.name=='Local Agent' and not (target/'release-public-key.hex').exists()
    with pytest.raises(ValueError):boot.verify_installed(target,'0.4.1')
    (target/'release-public-key.hex').write_text(public)
    assert boot.verify_installed(target,'0.4.1')==meta
