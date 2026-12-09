"""Two simultaneous browser sessions against a single simulated operation."""
import asyncio
import os
from pathlib import Path
import re

from playwright.async_api import async_playwright

STATIC = Path(os.environ.get('PCC_STATIC','plexconfigcontrol/static')).resolve()
ORIGIN = 'https://pcc-progress.invalid'
HTML = r"""<!doctype html><p id="timer"></p><script type="module">
import {mountProgressText,trackOperationResponse} from '/operation-workspace.mjs';
const element=document.querySelector('#timer');
window.record=[];
new MutationObserver(()=>{
  const value=element.textContent.match(/(\d+):(\d+)$/);
  if(value)record.push(60*Number(value[1])+Number(value[2]));
}).observe(element,{childList:true});
const show=mountProgressText(element,'en',new AbortController().signal);
async function poll() {
  const sent=performance.now();
  try {
    const snapshot=await (await fetch('/status')).json();
    const {progress}=trackOperationResponse(snapshot,sent,performance.now());
    show(progress.active?progress.stage:'Completed',progress);
    if(!progress.active)return;
  } catch {
    show('Verifying',undefined);
  }
  setTimeout(poll,250);
}
poll();
</script>"""


WAKE_HTML = r"""<!doctype html><p id="timer"></p><script type="module">
import {mountProgressText,trackOperationResponse} from '/operation-workspace.mjs';
const wallNow=Date.now;
let offset=0, visibility='visible';
Date.now=()=>wallNow()+offset;
Object.defineProperty(document,'visibilityState',{get:()=>visibility});
const lifecycle=new AbortController();
const base={operation:'BACKUP',started:1,elapsed_seconds:110,active:true};
const show=mountProgressText(document.querySelector('#timer'),'en',lifecycle.signal,async signal=>{
  const sent=performance.now();
  const response=await fetch('/wake-status',{signal});
  if(!response.ok)throw Error('Offline');
  return trackOperationResponse(await response.json(),sent,performance.now());
});
show('Verifying',base);
window.simulate = (event, elapsed=0) => {
  offset+=elapsed;
  if(event==='hidden'||event==='visible'){
    visibility=event;
    document.dispatchEvent(new Event('visibilitychange'));
  } else if(event==='resume'){
    document.dispatchEvent(new Event(event));
  } else if(event==='pageshow'){
    window.dispatchEvent(new PageTransitionEvent(event,{persisted:true}));
  } else if(event==='oldPoll'){
    show('Verifying',base);
  } else if(event==='dispose'){
    lifecycle.abort();
  } else if(event){
    window.dispatchEvent(new Event(event));
  }
};
</script>"""


async def verify_wake(browser):
    page=await browser.new_page()
    requests=0
    result={}

    async def route(request):
        nonlocal requests
        url=request.request.url
        if url==ORIGIN+'/':
            return await request.fulfill(content_type='text/html',body=WAKE_HTML)
        if url.endswith('/operation-workspace.mjs'):
            return await request.fulfill(content_type='text/javascript',body=(STATIC/'operation-workspace.mjs').read_text())
        if url.endswith('/wake-status'):
            requests+=1
            if result.get('fail'):
                result.pop('fail')
                return await request.fulfill(status=503,body='Status temporarily unavailable')
            active=result.get('active',True)
            return await request.fulfill(json={'operation':{'kind':'BACKUP','phase':'RUNNING' if active else 'SUCCESS'},
                'progress':{'operation':'BACKUP','started':1,'elapsed_seconds':result['elapsed'],'active':active}})
        await request.abort()

    async def await_text(fragment):
        await page.wait_for_function("fragment=>document.querySelector('#timer').textContent.includes(fragment)",arg=fragment,timeout=7000)

    await page.route(ORIGIN+'/**',route)
    await page.goto(ORIGIN)
    await await_text('1:50')
    assert requests==0
    for event, seconds, clock in [('visible',170,'2:50'),('focus',230,'3:50'),
                                  ('pageshow',290,'4:50'),('resume',350,'5:50'),
                                  ('',410,'6:50')]:
        result['elapsed']=seconds
        if event=='visible':
            await page.evaluate("simulate('hidden')")
        # Wall time advances while the real monotonic clock advances only a few ms.
        await page.evaluate("([event])=>{simulate(event,60000);if(event==='visible')simulate('focus')}",[event])
        await await_text(clock)
        await page.evaluate("simulate('oldPoll')")
        await await_text(clock)
    assert requests==5, requests
    result.update(elapsed=470,fail=True)
    await page.evaluate("simulate('focus',60000)")
    await await_text('7:50')
    assert requests==7, requests
    result.update(elapsed=480,active=False)
    await page.evaluate("simulate('pageshow',60000)")
    await page.wait_for_function("document.querySelector('#timer').textContent==='Verifying'")
    await page.evaluate("simulate('oldPoll')")
    assert await page.locator('#timer').text_content()=='Verifying'
    await page.evaluate("simulate('dispose');simulate('focus',60000)")
    assert requests==8, requests
    await page.close()


async def test():
    browser_name = os.environ.get('PCC_TEST_BROWSER','chromium')
    async with async_playwright() as playwright:
        engine = playwright.chromium if browser_name=='msedge' else getattr(playwright,browser_name)
        executable = os.environ.get('PCC_SYSTEM_CHROMIUM')
        options = {'channel':'msedge'} if browser_name=='msedge' else {'executable_path':executable} if executable else {}
        first = await engine.launch(**options)
        second = await playwright.firefox.launch() if os.environ.get('PCC_CROSS_FIREFOX')=='1' else first
        loop=asyncio.get_running_loop()
        started=loop.time()

        async def open_page(browser, waits):
            page=await browser.new_page()
            requests=0

            async def route(request):
                nonlocal requests
                url=request.request.url
                if url==ORIGIN+'/':
                    return await request.fulfill(content_type='text/html',body=HTML)
                if url.endswith('/operation-workspace.mjs'):
                    return await request.fulfill(content_type='text/javascript',body=(STATIC/'operation-workspace.mjs').read_text())
                if url.endswith('/status'):
                    elapsed=loop.time()-started
                    requests+=1
                    delay=waits[requests % len(waits)]
                    if requests==3:
                        await asyncio.sleep(delay)
                        return await request.abort()
                    # An old sample and a subsequent response are deliberately uneven.
                    await asyncio.sleep(delay)
                    return await request.fulfill(json={'progress':{
                        'operation':'BACKUP','started':1,'elapsed_seconds':110.25+elapsed,
                        'stage':'Finishing' if elapsed>=3 else 'Verifying','active':elapsed<6}})
                await request.abort()

            await page.route(ORIGIN+'/**',route)
            await page.goto(ORIGIN)
            return page

        pages = await asyncio.gather(open_page(first,(0,.02,1.1)),open_page(second,(.8,.02,0)))
        await asyncio.gather(*(page.wait_for_function("document.querySelector('#timer').textContent.includes('Finishing')",timeout=12000) for page in pages))
        values = [await page.locator('#timer').text_content() for page in pages]
        seconds = [[int(part) for part in re.search(r'(\d+):(\d+)$',value).groups()] for value in values]
        assert abs((seconds[0][0]-seconds[1][0])*60+seconds[0][1]-seconds[1][1]) <= 1, values
        for page in pages:
            await page.wait_for_function("document.querySelector('#timer').textContent==='Completed'",timeout=12000)
            recorded=await page.evaluate('window.record')
            changing=list(dict.fromkeys(recorded))
            assert len(changing)>=5 and recorded==sorted(recorded), recorded
            assert all(b==a+1 for a,b in zip(changing,changing[1:])), recorded
            await page.wait_for_timeout(1100)
            assert await page.locator('#timer').text_content()=='Completed'
        await verify_wake(first)
        if second is not first:
            await verify_wake(second)
            await second.close()
        await first.close()
    print('Concurrent progress clock: jitter, one failed read, finalization and true completion, screen wake, tab return, focus, BFCache, retries and stale responses passed',flush=True)


if __name__=='__main__':
    asyncio.run(test())
