"""Measure pixels from browser screenshots of the shipped progress component."""
import io
import os
from pathlib import Path

from PIL import Image, ImageColor

STATIC=Path(os.environ.get('PCC_STATIC','plexconfigcontrol/static')).resolve()
BROWSER=os.environ.get('PCC_TEST_BROWSER','chromium')
OUTPUT=Path(os.environ.get('PCC_PROGRESS_EVIDENCE','dist/browser-screenshots/progress')) / BROWSER
ORIGIN='https://pcc-progress.invalid'
STAGES=(('BACKUP','CREATING_ARCHIVE'),('BACKUP','VERIFYING_ARCHIVE'),('BACKUP','PUBLISHING_ARCHIVE'),
        ('BACKUP','REMOVING_SNAPSHOT'),('RESTORE','VALIDATING'),('RESTORE','PREPARING'),
        ('RESTORE','RESTORING'),('RESTORE','REMOVING_SNAPSHOT'),('RESTORE','ROLLING_BACK'))

def route(request):
    name=request.request.url.removeprefix(ORIGIN+'/').removeprefix('assets/')
    if name in ('panel-app.css','panel-layout.css','approved-appearance.css','operation-workspace.mjs'):
        request.fulfill(content_type='text/css' if name.endswith('.css') else 'text/javascript',
                        body=(STATIC/name).read_text())
    elif not name:
        request.fulfill(content_type='text/html',body='''<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
          <link rel="stylesheet" href="/panel-app.css"><link rel="stylesheet" href="/panel-layout.css">
          <style>h1,p{margin:0;line-height:24px}</style><main class="pcc-shell" style="padding:20px"><h1>Archive progress</h1>
          <script type="module">
          import {mountProgressText,mountStageProgress} from '/operation-workspace.mjs';
          window.renderPcc=({stages,theme,language})=>{
            document.documentElement.lang=language;
            const destination=document.querySelector('main');
            destination.dataset.theme=theme;
            for(const [operation,stage] of stages){
              const row=document.createElement('section');
              row.innerHTML='<p></p><div class="pcc-stage-progress"><progress max="100"></progress></div>';
              destination.append(row);
              mountProgressText(row.querySelector('p'),language,new AbortController().signal)
                (stage,{active:true,elapsed_seconds:300,stage_percent:50});
              mountStageProgress(row.querySelector('div'),operation)(true,{operation,active:true,stage_percent:50});
            }
          };
          </script></main>''')
    else:
        request.abort()

def same(rgb, wanted):
    return all(abs(a-b)<=2 for a,b in zip(rgb,wanted))

def main():
    from playwright.sync_api import sync_playwright

    OUTPUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='msedge') if BROWSER=='msedge' else getattr(p,BROWSER).launch()
        checks=0
        for width in (1366, 820, 390):
            for theme in ('light','dark'):
                accent=ImageColor.getrgb('#ff6715' if theme=='light' else '#ffbf00')
                track=ImageColor.getrgb('#a5adb6' if theme=='light' else '#435268')
                for language in ('pl','en'):
                    page=browser.new_page(viewport={'width':width,'height':1050},device_scale_factor=1,color_scheme=theme)
                    page.route(ORIGIN+'/**',route)
                    page.goto(ORIGIN)
                    page.wait_for_function('typeof window.renderPcc === "function"')
                    page.evaluate('options=>window.renderPcc(options)',dict(theme=theme,language=language,stages=STAGES))
                    rows=page.locator('main section')
                    for index,value in enumerate((10,50,90)):
                        bar=rows.nth(index).locator('progress')
                        bar.evaluate('(e,value)=>{e.value=value}',value)
                        image=Image.open(io.BytesIO(bar.screenshot(scale='css'))).convert('RGB')
                        w,h=image.size
                        # Sample the interior of the colored fill and of the unfilled track, away from both caps.
                        assert h==16,(BROWSER,theme,width,value,image.size)
                        assert all(same(image.getpixel((round(w*value/200),y)),accent) for y in range(h)),(BROWSER,theme,width,value,'fill height')
                        assert all(same(image.getpixel((round(w*(100+value)/200),y)),track) for y in range(h)),(BROWSER,theme,width,value,'track height')
                        checks+=1
                    meter=rows.nth(3).locator('.pcc-stage-progress')
                    meter.locator('progress').evaluate("(e)=>e.removeAttribute('value')")
                    page.add_style_tag(content='.pcc-stage-progress::after{animation-play-state:paused!important;animation-delay:-1.5s!important}')
                    sample=Image.open(io.BytesIO(meter.screenshot(scale='css'))).convert('RGB')
                    w,h=sample.size
                    assert h==16 and any(all(same(sample.getpixel((x,y)),accent) for y in range(h)) for x in range(w))
                    assert not meter.locator('progress').get_attribute('value')
                    page.wait_for_function("document.querySelector('main section p').textContent.includes('5:01') || document.querySelector('main section p').textContent.includes('5:02')",timeout=4000)
                    page.screenshot(path=str(OUTPUT/f'{width}-{theme}-{language}.png'),full_page=True)
                    page.close()
        print(f'{BROWSER}: {checks} rendered determinate checks and 12 rendered animated checks; timer advanced')
        browser.close()


if __name__ == '__main__':
    main()
