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
        if second is not first:
            await second.close()
        await first.close()
    print('Concurrent progress clock: jitter, one failed read, finalization and true completion passed',flush=True)


if __name__=='__main__':
    asyncio.run(test())
