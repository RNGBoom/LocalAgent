import base64
import hashlib
import importlib.util
import json
import shutil
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import agent_app as app
import release_policy as policy
import updater
import pytest


def load_boot(root):
    spec=importlib.util.spec_from_file_location('boot041',root/'launcher.py');boot=importlib.util.module_from_spec(spec);spec.loader.exec_module(boot);boot.ROOT=root;return boot


def test_signed_github_update_with_full_payload(tmp_path):
    crypto=pytest.importorskip('cryptography.hazmat.primitives.asymmetric.ed25519')
    from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    key=crypto.Ed25519PrivateKey.generate();original=Path(app.__file__).resolve().parents[2]
    root=tmp_path/'app';shutil.copytree(original,root,ignore=shutil.ignore_patterns('data','runtime','__pycache__'))
    (root/'release-public-key.hex').write_text(key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex(),encoding='ascii')
    manifest=root/'versions'/app.VERSION/'manifest.json';meta=json.loads(manifest.read_text());meta['signature']=base64.b64encode(key.sign(policy.canonical_manifest(meta))).decode();updater.atomic_json(manifest,meta)
    boot=load_boot(root);assert boot.verify_installed(root,app.VERSION)==meta
    # Synthetic successor with the exact current runtime files except the version labels.
    nxt='0.4.2';prefix=f'LocalAgentApp/versions/{nxt}/'
    payload={name:(manifest.parent/name).read_bytes().replace(b'0.4.1',b'0.4.2') for name in policy.FILES}
    newer={'format':1,'version':nxt,'product':policy.PRODUCT,'sha256':{name:hashlib.sha256(raw).hexdigest() for name,raw in payload.items()}}
    newer['signature']=base64.b64encode(key.sign(policy.canonical_manifest(newer))).decode()
    archive=tmp_path/f'LocalAgentApp-{nxt}.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for name,raw in payload.items():z.writestr(prefix+name,raw)
        z.writestr(prefix+'manifest.json',json.dumps(newer))
    raw=archive.read_bytes();release={'tag_name':'v'+nxt,'assets':[{'name':archive.name,'digest':'sha256:'+hashlib.sha256(raw).hexdigest(),'size':len(raw),'browser_download_url':'https://github.com/RNGBoom/LocalAgent/releases/download/v'+nxt+'/'+archive.name}]}
    with patch.object(updater,'fetch',side_effect=[json.dumps(release).encode(),raw]):
        metadata=updater.get_release('RNGBoom/LocalAgent');assert updater.download_release(metadata)==raw
    assert updater.install_archive(root,archive,app.VERSION)==nxt
    assert boot.verify_installed(root,nxt)==newer
    assert boot.current_version()==nxt
    assert json.loads((root/'pending-update.json').read_text())=={'previous':app.VERSION,'version':nxt}
    # The independent launcher rejects tampering and still knows the signed previous version.
    (root/'versions'/nxt/'actor.py').write_text('# tamper')
    with pytest.raises(ValueError):boot.verify_installed(root,nxt)
    assert boot.verify_installed(root,app.VERSION)==meta


def test_runtime_channels_never_reuse_preview_as_signed(tmp_path):
    root=Path(app.__file__).resolve().parents[2];boot=load_boot(root);boot.ROOT=tmp_path
    name='py313-'+'a'*12;exe=tmp_path/'runtime'/name/'Scripts'/'python.exe';exe.parent.mkdir(parents=True);exe.touch()
    updater.atomic_json(tmp_path/'runtime.json',{'runtime':name,'lock':'win64-cp313-v2','channel':'preview'})
    assert boot.runtime_exe('preview')==exe and boot.runtime_exe('signed') is None
    updater.atomic_json(tmp_path/'runtime.json',{'runtime':name,'lock':'win64-cp313-v2','channel':'signed'})
    assert boot.runtime_exe('signed')==exe and boot.runtime_exe('preview') is None


def test_initial_guided_manifest_strict(tmp_path):
    root=Path(app.__file__).resolve().parents[2];boot=load_boot(root)
    assert boot.initial_manifest()['version']==app.VERSION
    assert len(boot.PACKAGES)==13
    assert all(len(entry[3])==64 for entry in boot.PACKAGES)
    with pytest.raises(ValueError):boot.verify_installed(root,app.VERSION)
