"""One-time release-owner operation. Run locally, never share the encrypted private key."""
import argparse
import hashlib
from getpass import getpass
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import os


def main():
    p=argparse.ArgumentParser();p.add_argument('new_private_directory',type=Path);a=p.parse_args()
    d=a.new_private_directory.resolve()
    if d.exists():raise SystemExit('Choose a new private directory outside the repository and release folders.')
    password=getpass('New private key passphrase (at least 12 characters): ')
    if len(password)<12 or password!=getpass('Repeat passphrase: '):raise SystemExit('Passphrase mismatch or too short')
    key=Ed25519PrivateKey.generate();d.mkdir(mode=0o700,parents=True)
    raw=key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.BestAvailableEncryption(password.encode('utf-8')))
    fd=os.open(d/'release-private.pem',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:f.write(raw)
    pub=key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
    (d/'release-public-key.hex').write_text(pub.hex()+'\n',encoding='ascii')
    print('Public key fingerprint SHA-256:',hashlib.sha256(pub).hexdigest())
    print('Store the encrypted private key and its passphrase separately. Never put it in Git or a release.')

if __name__=='__main__':main()
