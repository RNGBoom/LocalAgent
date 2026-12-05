"""Offline signing of a built release with an existing user-owned Ed25519 PEM key.
Never store the private key in the repository or release archive. The public key
must be provisioned independently and all allowed rollback versions signed.
"""
import argparse,base64,hashlib,json,sys,zipfile
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from getpass import getpass

sys.path.insert(0,str(Path(__file__).resolve().parent/'src'))
from release_policy import canonical_manifest,parse_json,verify_manifest

a=argparse.ArgumentParser();a.add_argument('archive',type=Path);a.add_argument('key',type=Path);a.add_argument('output',type=Path);a.add_argument('--encrypted',action='store_true');args=a.parse_args()
if args.output.exists() or args.output.resolve()==args.archive.resolve():raise SystemExit('Choose a new output file')
password=getpass('Private key password: ').encode() if args.encrypted else None
key=serialization.load_pem_private_key(args.key.read_bytes(),password=password)
if not isinstance(key,Ed25519PrivateKey):raise SystemExit('Require Ed25519 private key')
with zipfile.ZipFile(args.archive) as z:
    names=z.namelist()
    manifests=[n for n in names if n.endswith('/manifest.json')]
    if len(manifests)!=1 or len({n.casefold() for n in names})!=len(names):
        raise SystemExit('Invalid package layout')
    mf=manifests[0]
    meta=parse_json(z.read(mf))
    prefix=mf.rsplit('/',1)[0]+'/'
    hashes=verify_manifest(meta,meta['version'],None,unsigned_preview=True)
    expected={mf,*(prefix+n for n in hashes),*('LocalAgentApp/'+n for n in ('README.md','current.json','start.cmd','launcher.py','install.cmd'))}
    if set(names)!=expected or prefix!='LocalAgentApp/versions/'+meta['version']+'/':
        raise SystemExit('Unexpected package members')
    for n,h in hashes.items():
        if hashlib.sha256(z.read(prefix+n)).hexdigest()!=h:raise SystemExit('Package checksum mismatch: '+n)
    meta['signature']=base64.b64encode(key.sign(canonical_manifest(meta))).decode()
    with zipfile.ZipFile(args.output,'x',zipfile.ZIP_DEFLATED) as out:
        for n in names:out.writestr(z.getinfo(n),json.dumps(meta,indent=2).encode() if n==mf else z.read(n))
print('Public key:',key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw).hex())
print('Archive SHA-256:',hashlib.sha256(args.output.read_bytes()).hexdigest())
