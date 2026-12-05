"""Offline equivalent-corpus comparison of 0.3.6 recovery and 0.3.7 retrieval."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

SCENARIOS=('complete','conflict','missing')
GOAL='Kernel-Power shutdown and boot, wake and keyboard evidence'
EVENTS=(
    ('power','shutdown at 22:00','2026-01-01T22:00:00+03:00,Kernel-Power,1074,shutdown at 22:00'),
    ('boot','boot at 08:00','2026-01-02T08:00:00+03:00,Kernel-Boot,27,boot at 08:00'),
    ('wake','wake at 07:59:58','2026-01-02T07:59:58+03:00,Power-Troubleshooter,1,wake at 07:59:58'),
)


def run(legacy):
    import agent_core as core
    if not legacy:
        import research_pipeline as pipe

    for scenario in SCENARIOS:
        expected = EVENTS[:-1] if scenario=='missing' else EVENTS
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp).resolve()
            source=path/'corpus';source.mkdir()
            for n in range(80):
                (source/f'{n:03}.txt').write_text('Synthetic unrelated notes.',encoding='utf-8')
            (source/'random.csv').write_text('timestamp,provider,event_id,message\n'+'\n'.join(e[2] for e in expected),encoding='utf-8')
            (source/'secondary-report.txt').write_text('boot at 09:00\n' if scenario=='conflict' else 'Secondary summary.',encoding='utf-8')
            registry=core.Registry(path/'data')
            workspace=registry.create('Research',[str(source)],'mock')
            reader=core.EvidenceReader(workspace)
            started=time.perf_counter()
            reader.index()
            if legacy:
                stats=[]
                core.recovery_search(reader,GOAL,stats.append)
                excerpts=reader.public_evidence()
                expected_found=sum(any(token in row['text'] and row['path']=='random.csv' for row in excerpts) for _,token,_ in expected)
                work={'scanned_chars':stats[-1]['scanned_chars'],'visits':stats[-1]['visited']}
            else:
                questions=tuple(pipe.Question(key,key,(key if key!='power' else 'shutdown',)) for key,_,_ in EVENTS)
                results,counts=pipe.retrieve(reader,questions,lambda:None)
                expected_found=sum(any(token in row['text'] and row['path']=='random.csv' for row in results[key]) for key,token,_ in expected)
                work={'scanned_chars':counts['scanned_chars'],'files_read':counts['files_touched']}
            print(json.dumps({'version':'0.3.6' if legacy else '0.3.7','scenario':scenario,'expected':len(expected),
                              'found':expected_found,'wall_seconds':round(time.perf_counter()-started,4),**work}))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--baseline',type=Path,help='Generated 0.3.6 version directory')
    parser.add_argument('--candidate',type=Path,help='Generated 0.3.7 version directory')
    parser.add_argument('--child',choices=('legacy','preview'))
    args=parser.parse_args()
    if args.child:
        run(args.child=='legacy')
        return
    for model,directory in [('legacy',args.baseline),('preview',args.candidate)]:
        if directory is not None:
            subprocess.run([sys.executable,str(Path(__file__).resolve()),'--child',model],check=True,
                           env={**os.environ,'PYTHONPATH':str(directory.resolve()),'PYTHONDONTWRITEBYTECODE':'1'},
                           timeout=45)


if __name__=='__main__':
    main()
