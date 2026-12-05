"""Offline Chromium DOM smoke with an isolated profile and a simulated native bridge."""

import argparse
from pathlib import Path
import subprocess
import tempfile

FIXTURE = r"""
<script>
const example = {id:'job',status:'partial',title:'Power evidence',answer:'Committed fixture answer',
  questions:[{title:'Пробуждение',status:'insufficient'}],coverage:{files_touched:2,indexed_files:3},
  evidence:[{id:'E1',kind:'record',line:1,line_end:3,part:1,path:'source.txt',text:'Literal fixture',excerpt_sha256:'example'}]};
let snapshot = {version:'0.3.8',preview:true,settings:{model:'mock',context:8192,mode:'agent',motion:false,theme:'dark'},
  workspaces:[{id:'space',name:'Research',mode:'research',grants:[{path:'example'}]}],active_workspace:'space',
  chats:[{id:'chat',title:'Fixture',count:0}],active:'chat',messages:[],offset:0,busy:false,update_busy:false,activity:[]};
let queued = false, didGap = false, sent = null;
const sleep = n=>new Promise(r=>setTimeout(r,n));
window.pywebview = {api:{
  state:async()=>structuredClone(snapshot),ready:async()=>true,
  action:async (name,p)=>{
    if(name==='jobs_list')return {ok:true,value:[example]};
    if(name==='get_job')return {ok:true,value:example};
    if(name==='send'){
      sent=p;
      snapshot={...snapshot,messages:[{role:'user',content:p.text}],busy:true};
      queued=true;
      return {ok:true,value:structuredClone(snapshot)};
    }
    return {ok:false,error:'unexpected '+name};
  },
  poll:async cursor=>{
    if(queued){
      queued=false;didGap=true;
      snapshot={...snapshot,messages:[...snapshot.messages,{role:'assistant',content:'Recovered from snapshot',...example}],
        offset:20,busy:false,activity:[{type:'retrieved',coverage:example.coverage,evidence:1,questions:example.questions}]};
      snapshot.messages[1].content='Recovered from snapshot';
      return {gap:true,offset:20,events:[],busy:false,update_busy:false};
    }
    return {gap:false,offset:cursor,events:[],busy:false,update_busy:false};
  }
}};
window.dispatchEvent(new Event('pywebviewready'));
const assert=(condition,message)=>{if(!condition)throw Error(message)};
(async()=>{
  await sleep(120);
  assert(document.getElementById('version').textContent.includes('Preview'),'preview badge');
  assert(document.getElementById('input').getBoundingClientRect().bottom<=innerHeight+1,'composer visible');
  const menu=document.getElementById('jobsButton');
  if(!menu.getClientRects().length)document.getElementById('toggleLeft').click();
  menu.focus();menu.click();await sleep(30);
  assert(document.querySelector('.shell').inert,'background inert');
  document.querySelector('#jobsRows button').click();await sleep(30);
  assert(document.getElementById('jobQuestions').textContent.includes('Недостаточно данных'),'question status');
  document.querySelector('#jobEvidence button').click();
  assert(document.getElementById('evText').textContent==='Literal fixture','source view');
  document.getElementById('cancelModal').click();await sleep(30);
  assert(document.getElementById('jobAnswer').textContent===example.answer,'return to report');
  document.getElementById('cancelModal').click();await sleep(30);
  document.getElementById('cancelModal').click();
  assert(!document.querySelector('.shell').inert && document.activeElement===menu,'restore focus');
  const input=document.getElementById('input');
  input.value='Synthetic message';document.getElementById('send').click();await sleep(550);
  assert(sent?.request_id?.length===32,'stable request ID type');
  assert(didGap && document.querySelector('#messages').textContent.includes('Recovered from snapshot'),'poll gap resync');
  document.body.setAttribute('data-audit','PASS');
})().catch(error=>document.body.setAttribute('data-audit','FAIL '+error.message));
</script>
"""


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('browser',type=Path)
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    html=(root/'src/interface.html').read_text(encoding='utf-8')
    with tempfile.TemporaryDirectory(dir=root) as work:
        work=Path(work)
        path=work/'fixture.html'
        path.write_text(html.replace('</body>',FIXTURE+'</body>'),encoding='utf-8')
        for layout in ('1360,850','650,540'):
            result=subprocess.run([str(args.browser),'--headless','--disable-gpu','--no-first-run',
                                   '--disable-background-networking','--disable-component-update',
                                   '--user-data-dir='+str(work/('profile'+layout.split(',')[0])),
                                   '--window-size='+layout,'--virtual-time-budget=2500','--dump-dom',path.as_uri()],
                                  capture_output=True,encoding='utf-8',errors='replace',timeout=35,
                                  creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            match=next((x for x in result.stdout.splitlines() if '<body' in x[:200] and 'data-audit=' in x[:400]),'')
            if result.returncode or 'data-audit="PASS"' not in match:
                raise RuntimeError(f'{layout}: exit {result.returncode} {match[:400]} {result.stderr[-600:]}')
            print(layout, 'PASS: layout, focus, evidence, questions, request ID, poll resync')


if __name__=='__main__':
    main()
