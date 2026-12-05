"""Generate the Local Agent preview package from independent source modules."""
from pathlib import Path
import argparse,hashlib,io,json,re,tokenize,zipfile,sys
HERE=Path(__file__).resolve().parent;SRC=HERE/'src';VERSION='0.4.1'

def rename(s,m):
    lines=s.splitlines(keepends=True)
    tokens=list(tokenize.generate_tokens(io.StringIO(s).readline))
    for token in reversed(tokens):
        if token.type==tokenize.NAME and token.string in m:
            row,start=token.start
            end=token.end[1]
            lines[row-1]=lines[row-1][:start]+m[token.string]+lines[row-1][end:]
    return ''.join(lines)

def build(out):
    for path in [*SRC.glob('*.py'), SRC/'interface.html', HERE/'INSTALL.md', HERE/'README.md', HERE/'tests'/'ui_smoke.py']:
        if re.search(r'\?{3,}|\ufffd',path.read_text(encoding='utf-8')):
            raise ValueError(f'Corrupted localization in {path.name}')
    root=Path(out)/'LocalAgentApp';d=root/'versions'/VERSION;d.mkdir(parents=True,exist_ok=True)
    legacy=(SRC/'agent_core.py').read_text(encoding='utf-8').replace("if __name__=='__main__': main()",'')
    w=(SRC/'workspaces.py').read_text(encoding='utf-8').replace('from __future__ import annotations','');w=rename(w,{'Workspace':'ResearchWorkspace','SKIP':'RESEARCH_SKIP','MAX_FILES':'GRANT_MAX_FILES'})
    r=(SRC/'research.py').read_text(encoding='utf-8').replace('from __future__ import annotations','');r='\n'.join(x for x in r.splitlines() if not x.startswith(('from workspaces import','from agent_core import')));r=rename(r,{'SYSTEM':'RESEARCH_SYSTEM','TOOLS':'RESEARCH_TOOLS','SKIP':'RESEARCH_SKIP','VERSION':'RESEARCH_VERSION','MODEL':'RESEARCH_MODEL'})
    (d/'agent_core.py').write_bytes(('from __future__ import annotations\n'+legacy+'\n# --- Workspaces (generated from workspaces.py) ---\n'+w+'\n# --- Research engine (generated from research.py) ---\n'+r+"\nif __name__=='__main__': main()\n").encode())
    s=(SRC/'agent_app.py').read_text(encoding='utf-8')
    for key,name in [('HTML','interface.html')]:s=s.replace(key+'=__'+key+'__',key+'='+repr((SRC/name).read_text(encoding='utf-8')),1)
    s=s.replace('# RUNTIME_COMPONENTS',(SRC/'runtime_setup.py').read_text(encoding='utf-8'),1);(d/'agent_app.py').write_bytes(s.encode())
    sys.path.insert(0,str(SRC))
    from release_policy import FILES, PRODUCT
    for name in sorted(FILES-{'agent_app.py','agent_core.py'}):
        (d/name).write_bytes((SRC/name).read_text(encoding='utf-8').encode())
    policy = (SRC/'release_policy.py').read_text(encoding='utf-8')
    bootstrap = (SRC/'bootstrap.py').read_text(encoding='utf-8')
    bootstrap = '\n'.join(line for line in bootstrap.splitlines() if not line.startswith('from release_policy import'))
    network=(SRC/'updater.py').read_text(encoding='utf-8')
    net_imports='import urllib.request, urllib.error, ssl, time, tempfile, os\nfrom urllib.parse import urlsplit\n'
    helpers=network[network.index('GITHUB_HOSTS='):network.index('def install_archive')]+network[network.index('def valid_url'):network.index('def get_release')]
    runtime=(SRC/'runtime_setup.py').read_text(encoding='utf-8').replace('import updater\n','').replace('updater.','')
    (root/'launcher.py').write_bytes((policy+'\n'+net_imports+'\n'+helpers+'\n'+runtime+'\n'+bootstrap+'\n').encode())
    start=(SRC/'start.cmd').read_text(encoding='utf-8').replace('\n','\r\n')
    (root/'start.cmd').write_bytes(start.encode())
    (root/'install.cmd').write_bytes((SRC/'install.cmd').read_text(encoding='ascii').replace('\n','\r\n').encode('ascii'))
    (root/'current.json').write_bytes(json.dumps({'version':VERSION}).encode())
    (root/'README.md').write_bytes((HERE/'INSTALL.md').read_text(encoding='utf-8').encode())
    files=sorted(FILES)
    meta={'format':1,'version':VERSION,'product':PRODUCT,'sha256':{n:hashlib.sha256((d/n).read_bytes()).hexdigest() for n in files}}
    for name in files:
        compile((d/name).read_bytes(),name,'exec')
    (d/'manifest.json').write_bytes(json.dumps(meta,indent=2).encode())
    archive=Path(out)/f'LocalAgentApp-{VERSION}.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for path in [root/'README.md',root/'current.json',root/'start.cmd',root/'install.cmd',root/'launcher.py',*(d/n for n in files+['manifest.json'])]:
            entry=zipfile.ZipInfo(path.relative_to(root.parent).as_posix(),(2026,1,1,0,0,0))
            entry.create_system=3
            entry.external_attr=0o100644<<16
            z.writestr(entry,path.read_bytes(),compress_type=zipfile.ZIP_DEFLATED)
    print(archive,archive.stat().st_size,hashlib.sha256(archive.read_bytes()).hexdigest())
    return archive


if __name__=='__main__':
    a=argparse.ArgumentParser()
    a.add_argument('--out',type=Path,default=HERE/'dist')
    build(a.parse_args().out)
