"""Chromium integration test against the actual Backend with a simulated local model."""
from pathlib import Path
import tempfile,time,json,os
from unittest.mock import patch
from playwright.sync_api import sync_playwright
import agent_app as app
import agent_core as core

SCREENSHOTS=Path(os.environ.get('LOCALAGENT_UI_SCREENSHOTS','ui-screenshots'));SCREENSHOTS.mkdir(parents=True,exist_ok=True)

class Model:
    def __init__(self):self.n=0
    def call(self,p,emit,cancel,deadline):
        self.n+=1
        if p.get('format')=='json':
            user=json.loads(p['messages'][-1]['content']);e=user['evidence'][0]
            text=json.dumps({'question_id':user['question_id'],'observations':[{'evidence_id':e['id'],'quote':e['text']}],
                             'contradictions':[]})
        else:
            text=''
            for i in range(14):
                part=f'Проверка прокрутки, фрагмент {i+1}. '+('Синтетический потоковый ответ. '*24)+'\n\n'
                text+=part;emit({'type':'delta','channel':'content','text':part});time.sleep(.12)
        return {'message':{'role':'assistant','content':text},'done_reason':'stop','eval_count':50,
                'prompt_eval_count':100,'eval_duration':500000000}

with tempfile.TemporaryDirectory() as td:
    root=Path(td)/'LocalAgentApp';root.mkdir();src=Path(td)/'Laptop-Diagnostics';src.mkdir();(src/'events.log').write_text('2026-12-05T05:23:00+03:00 Kernel-Boot SYNTHETIC event\n2026-12-05T05:24:00+03:00 EC SYNTHETIC event\n',encoding='utf-16');b=app.Backend(root/'data',root)
    with patch.object(core,'Ollama',side_effect=Model),sync_playwright() as pw:
        browser_opts={'headless':True,'chromium_sandbox':os.name=='nt'};exe=os.environ.get('LOCALAGENT_CHROMIUM')
        if exe:browser_opts['executable_path']=exe
        elif Path('/usr/bin/chromium').is_file():browser_opts['executable_path']='/usr/bin/chromium'
        if os.name!='nt':browser_opts['args']=['--no-sandbox','--disable-dev-shm-usage']
        browser=pw.chromium.launch(**browser_opts);page=browser.new_page(viewport={'width':1360,'height':850},device_scale_factor=1);errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.expose_function('hostState',b.state);page.expose_function('hostAction',b.action);page.expose_function('hostPoll',b.poll);page.expose_function('hostReady',lambda:True)
        page.set_content(app.HTML)
        page.evaluate('''() => {window.pywebview={api:{state:()=>hostState(),action:(n,p)=>hostAction(n,p),poll:o=>hostPoll(o),ready:()=>hostReady()}};window.dispatchEvent(new Event('pywebviewready'));}''');page.wait_for_function("() => document.querySelector('#workspaceSelect').options.length===1")
        page.click('#workspaceNew');page.fill('#wsName','Диагностика ноутбука');page.click('#addPath');assert 'Введите путь' in page.locator('#grantFeedback').inner_text();page.fill('#grantPath',str(src/'missing'));page.click('#addPath');page.wait_for_function("() => document.querySelector('#grantFeedback').textContent.includes('Не удалось добавить')");page.fill('#grantPath',str(src));page.click('#addPath');page.wait_for_function("() => document.querySelector('#grantCount').textContent.includes('1')");assert str(src) in page.locator('#grantList').inner_text();page.click('#saveWorkspace');page.click('#cancelModal');assert page.locator('#wsName').input_value()=='Диагностика ноутбука';assert str(src) in page.locator('#grantList').inner_text();page.click('#saveWorkspace');page.click('#confirmModal');page.wait_for_function("() => document.querySelector('#workspaceSelect').options.length===2");assert page.locator('#diagnostics').is_visible();assert 'Только чтение' in page.locator('#modeLabel').inner_text();page.click('#diagnostics');assert 'экспортированных' in page.locator('#input').input_value();page.click('#send')
        page.wait_for_function("() => document.querySelector('.evidence-box')",timeout=12000)
        assert page.locator('.question-state').count()>0
        page.wait_for_timeout(350)
        assert not page.locator('body').inner_text().count('?'*3)
        page.screenshot(path=str(SCREENSHOTS/'LocalAgent-0.4.1-research.png'))
        page.locator('.body .source-ref').first.click()
        assert 'SYNTHETIC' in page.locator('#evText').inner_text()
        assert page.locator('#dialog').get_attribute('aria-modal')=='true'
        page.screenshot(path=str(SCREENSHOTS/'LocalAgent-0.4.1-evidence.png'))
        page.keyboard.press('Escape')
        page.click('#jobsButton');assert 'Частично' in page.locator('#jobsRows').inner_text()
        page.click('#jobsRows button');assert 'Kernel-Boot' in page.locator('#jobAnswer').inner_text()
        page.click('#jobEvidence button');page.click('#cancelModal')
        assert page.locator('#jobAnswer').is_visible()
        page.click('#cancelModal');page.click('#cancelModal')
        page.click('#workspaceAccess');assert str(src) in page.locator('#grantList').inner_text();page.screenshot(path=str(SCREENSHOTS/'LocalAgent-0.4.1-permissions.png'));page.click('#cancelModal')
        page.click('#settings');r=page.locator('#dialog').bounding_box();assert abs(r['x']+r['width']/2-680)<3;page.screenshot(path=str(SCREENSHOTS/'LocalAgent-0.4.1-settings.png'));page.click('#cancelModal')
        with patch.object(app.actor,'demo',return_value={'status':'completed','coverage':{'requests':5,'pages':3,'denied':0},'markdown':'# SYNTHETIC Argus report\nGET /api/items'}):
            page.click('#actorLab');page.wait_for_function("() => document.querySelector('#labStatus').textContent.includes('Готов')")
            page.click('#labRun');page.wait_for_function("() => document.querySelector('#labStatus').textContent.includes('выполнен')",timeout=5000)
            assert 'GET /api/items' in page.locator('#labOutput').inner_text();assert 'Запросы: 5' in page.locator('#labInfo').inner_text()
            page.screenshot(path=str(SCREENSHOTS/'LocalAgent-0.4.1-actor-lab.png'));page.click('#cancelModal')
        page.click('#newChat');page.wait_for_function("() => !document.querySelector('.body')");page.click('#extractSearch');assert page.locator('#input').input_value().startswith('Поиск без ИИ:');page.fill('#input','Поиск без ИИ: Kernel-Boot');page.click('#send');page.wait_for_function("() => document.querySelector('.body') && document.querySelector('.body').textContent.includes('Поиск без модели')");assert b.current()['messages'][-1]['answer_origin']=='deterministic_extract';assert not b.current()['messages'][-1]['metrics'];
        page.click('#modeChat');page.wait_for_function("() => document.querySelector('#modeLabel').textContent.includes('без инструментов')");assert page.locator('.body').count()==0
        page.fill('#input','Проверка потокового чата')
        page.click('#send')
        page.wait_for_function("() => {let s=document.querySelector('#scroll');return document.querySelector('#live') && s.scrollHeight-s.clientHeight>180 && s.scrollTop>100}",timeout=5000)
        page.evaluate("document.querySelector('#scroll').scrollTop=0")
        page.wait_for_function("() => !document.querySelector('#jump').classList.contains('hidden')",timeout=2000)
        assert page.locator('#jump').is_visible()
        page.wait_for_function("() => document.querySelector('.body')",timeout=12000)
        assert page.evaluate("document.querySelector('#scroll').scrollTop")<50
        for w,h in [(620,480),(800,600),(1024,768),(1920,1080)]:
            page.set_viewport_size({'width':w,'height':h});page.wait_for_timeout(100);assert page.locator('#input').is_visible();box=page.locator('#input').bounding_box();assert box['y']+box['height']<=h
        assert not errors,errors;print('UI PASS: real Backend bridge, workspace creation, diagnostic preset, streaming scroll, evidence, jobs, permissions, centered settings, workspace switch, 4 layouts; no JS exceptions');browser.close()
