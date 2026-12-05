"""Compare deterministic retrieval on 0.3.7 and 0.3.8. No live model or network."""
import argparse
import inspect
import json
from pathlib import Path
import tempfile
import time
import os
import subprocess
import sys

HAR=json.dumps({'log':{'entries':[{'request':{'url':'https://example.test/api/items?page=2&token=PRIVATE_SENTINEL','method':'GET'},'response':{'status':200,'content':{'text':'PRIVATE_SENTINEL','mimeType':'application/json'}}}]}})
SCENARIOS=[
    ('long_log','Найди unique_marker',{'long.log':'irrelevant\n'*24000+'unique_marker shutdown at 08:00\n'},['unique_marker'],[]),
    ('technical_bilingual','Найди способ пагинации каталога и источник данных карточек товара',{'data.log':'GET /api/items returned next_cursor\n'},['/api/items','next_cursor'],[]),
    ('date_scope','Найди shutdown за 4–5 декабря 2026 года',{'events.log':'2026-01-03 shutdown at 10:00\n2026-12-05 shutdown at 08:00\n'},['2026-12-05'],['2026-01-03']),
    ('har_routes','Исследуй HAR: маршруты API',{'network.har':HAR},['/api/items','Query names: page'],['PRIVATE_SENTINEL']),
    ('structured_secrets','Найди shutdown',{'data.json':'{"event":"shutdown","access_token":"PRIVATE_SENTINEL"}'},['shutdown'],['PRIVATE_SENTINEL']),
]

def child():
    import agent_core as core
    import research_pipeline as pipe
    for name,goal,files,required,forbidden in SCENARIOS:
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);source=root/'input';source.mkdir()
            for path,text in files.items():(source/path).write_text(text,encoding='utf-8')
            reg=core.Registry(root/'data');space=reg.create('Research',[str(source)],'mock')
            spec=pipe.resolve_task(goal,space.id,'chat',[])
            reader=core.EvidenceReader(space);start=time.perf_counter();reader.index()
            opts={'date_start':spec.date_start,'date_end':spec.date_end} if hasattr(spec,'date_start') else {}
            rows,c=pipe.retrieve(reader,spec.questions,lambda:None,**opts)
            all_text='\n'.join(e['text'] for records in rows.values() for e in records)
            found=sum(k in all_text for k in required);leaked=sum(k in all_text for k in forbidden)
            print(json.dumps({'version':pipe.VERSION,'case':name,'required':len(required),'found':found,'forbidden_present':leaked,'pass':found==len(required) and leaked==0,'bytes_read':c['bytes_read'],'wall_seconds':round(time.perf_counter()-start,4)},ensure_ascii=False))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--baseline',type=Path);p.add_argument('--candidate',type=Path);p.add_argument('--child',action='store_true');args=p.parse_args()
    if args.child:child()
    else:
        for path in (args.baseline,args.candidate):
            if path:subprocess.run([sys.executable,'-B',__file__,'--child'],env={**os.environ,'PYTHONPATH':str(path.resolve()),'PYTHONDONTWRITEBYTECODE':'1'},check=True,timeout=60)
