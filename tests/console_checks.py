"""Run from phase2 with the launcher stopped. Pass --hardware to operate both boards."""
from pathlib import Path
import asyncio, csv, json, ssl, subprocess, sys, time, urllib.request, urllib.error
import websockets
import aiomqtt
sys.path.insert(0,'.local/qa')
from playwright.sync_api import sync_playwright

host='192.168.137.1'
url='https://127.0.0.1:18081'
ctx=ssl.create_default_context(cafile='config/console-ca.local.pem')
hw='--hardware' in sys.argv
dest=Path('captures/hardware') if hw else Path('.local')
def request(path,code=200,body=None,token='',origin=url):
    req=urllib.request.Request(url+path,data=json.dumps(body).encode() if body is not None else None,
        headers={'Origin':origin,'Cookie':token,'Content-Type':'application/json'})
    try:
        res=urllib.request.urlopen(req,context=ctx,timeout=4)
    except urllib.error.HTTPError as e:
        res=e
    with res:
        assert res.status==code,(path,res.status,code)
        return res.headers,res.read()

async def check():
    for path in ['/api/status','/api/export-csv','/static/app.js','/api/benchmark/export/summary']:
        request(path,401)
    request('/api/start',401,{})
    request('/session',401,{'username':'operator','password':'wrong'})
    request('/session',403,{},origin='https://invalid.test')
    request('/api/status',401)
    print('PASS unauthenticated status, command, files and export blocked. Wrong password 401, foreign origin 403.')
    h,_=request('/session',body={'username':'operator','password':Path('config/dashboard.local.key').read_text().strip()})
    cookie=h['Set-Cookie']
    assert all(k in cookie for k in ['HttpOnly','Secure','SameSite=strict'])
    token=cookie.split(';')[0]
    request('/api/status',token=token)
    async def ws(auth,site):
        return await websockets.connect(url.replace('https','wss')+'/ws',ssl=ctx,origin=site,additional_headers={'Cookie':auth},proxy=None)
    for auth,site in [('',url),(token,'https://invalid.test')]:
        try: await ws(auth,site)
        except websockets.exceptions.InvalidStatus as exc:assert exc.response.status_code==403
        else:raise AssertionError("WSS allowed without authorization")
    sock=await ws(token,url)
    assert 'state' in json.loads(await sock.recv())
    request('/logout',body={},token=token)
    request('/api/status',401,token=token)
    await asyncio.wait_for(sock.wait_closed(),6)
    assert sock.close_code==1008
    print('PASS verified HTTPS and WSS. Session cookie flags checked. Foreign and anonymous WSS denied. Logout revoked HTTP and closed WSS.')
    try:
        async with aiomqtt.Client(host,8883,username='operator',password='invalid',tls_context=ctx,timeout=3):
            raise AssertionError('broker accepted invalid login')
    except aiomqtt.MqttError as exc:
        assert any("MQTTS credentials rejected" in line for line in Path("results/operator-events.jsonl").read_text(encoding="utf8").splitlines()[-3:])
        print('PASS broker rejected wrong password',exc)
    proc=subprocess.run([sys.executable,'-B','operator/mqtt_operator.py','status'],capture_output=True,timeout=20,check=True)
    status=json.loads(proc.stdout)
    assert status['state']=='IDLE'
    print('PASS MQTTS operator status on 8883')
    subprocess.run([sys.executable,'-B','tests/mqtt_negative.py',host],check=True,timeout=20)
    assert json.loads(subprocess.check_output([sys.executable,'-B','operator/mqtt_operator.py','status'],timeout=20))['next_command_id']==status['next_command_id']
    print('PASS negative MQTT cases did not advance the command ID')

def browser_tests():
    with sync_playwright() as p:
        # Only this disposable test profile uses the exact web certificate's SPKI pin.
        pin=Path('.local/web-pin.txt').read_text().strip()
        browser=p.chromium.launch(channel="chrome",headless=True,args=['--ignore-certificate-errors-spki-list='+pin])
        pg=browser.new_page(viewport={'width':1360,'height':940})
        errors=[]
        pg.on('pageerror',lambda e:errors.append(str(e)))
        pg.goto(url)
        pg.wait_for_selector('input[type=password]')
        pg.screenshot(path=dest/'console-login.png')
        pg.fill('input[type=password]',Path('config/dashboard.local.key').read_text().strip())
        pg.click('button')
        pg.wait_for_selector('#gateway')
        pg.wait_for_function("document.querySelector('#gateway').textContent==='Connected'")
        if hw:
            pg.wait_for_selector('#start:enabled',timeout=45000)
            pg.fill('[name=target_count]','8')
            pg.fill('[name=cycle_time_ms]','150')
            pg.fill('[name=inspection_time_ms]','550')
            pg.click('#start')
            pg.wait_for_function("document.querySelector('#inspected').textContent==='2'")
            pg.click('#toggle')
            pg.wait_for_selector('body[data-state=PAUSED]')
            pg.locator('#parts button').first.click()
            pg.screenshot(path=dest/'console-paused.png')
            pg.click('#toggle')
            pg.wait_for_selector('body[data-state=IDLE]')
            with pg.expect_download() as dl:pg.click('#export')
            with dl.value.path().open() as f: rows=list(csv.DictReader(f))
            assert [int(r['part_id']) for r in rows]==list(range(1,9))
            assert [int(r['part_id']) for r in rows if r['verdict']=='FAIL']==[2,5,8]
            pg.screenshot(path=dest/'console-complete.png')
            print('PASS authenticated 8-part production batch, pause, resume, CSV. Fail IDs 2, 5, 8.')
            pg.select_option('#mode','benchmark')
            for protocol in ['mqtt0','mqtt1']:
                pg.wait_for_selector('#begin:enabled')
                for k,v in [('protocol',protocol),('size','64'),('rate','50')]:
                    pg.select_option('#options [name='+k+']',v)
                previous=pg.evaluate('data.benchmark.run_id || null')
                pg.click('#begin')
                pg.wait_for_function("old => data.benchmark.status!=='starting' && data.benchmark.status!=='running' && (data.benchmark.error || (data.benchmark.run_id && data.benchmark.run_id !== old))",arg=previous,timeout=100000)
                state=pg.evaluate("data.benchmark")
                print(protocol,state.get("run_id"),state.get("error"),state.get("stats"))
                assert not state.get('error') and state['stats']['protocol']==protocol and state['stats']['unique_valid']>0
                pg.screenshot(path=dest/('console-'+protocol+'.png'))
            pg.select_option('#mode','production')
        pg.set_viewport_size({'width':375,'height':810})
        pg.wait_for_selector('#factory:visible')
        assert pg.evaluate('document.documentElement.scrollWidth<=innerWidth')
        pg.click('#logout')
        pg.wait_for_selector('input[type=password]')
        assert not errors,errors
        print('PASS Chrome sign in, mobile width, sign out, no JavaScript errors')
        browser.close()

if __name__=='__main__':
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    with open('.local/console-server.log','w',encoding='utf8') as log:
        proc=subprocess.Popen([sys.executable,'-B','-X','utf8','operator/server.py','--station-host',host,'--web-port','18081','--port-a','COM3' if hw else 'COM99'],stdout=log,stderr=log)
        try:
            for i in range(60):
                if proc.poll() is not None:raise RuntimeError('See .local/console-server.log')
                try:request('/login');break
                except OSError:time.sleep(.35)
            asyncio.run(check())
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            browser_tests()
        finally:
            proc.terminate()
            proc.wait()




