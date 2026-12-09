"""Verify actual selected POST names and both archive lists in the native QNAP UI."""
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'TrueNAS/tests'),str(Path(__file__).resolve().parents[2]/'TrueNAS')]
import execution_ui_e2e as execution
import mobile_archives_e2e as mobile
from playwright.sync_api import sync_playwright,expect
STATIC=Path(os.environ['PCC_STATIC']).resolve()
execution.STATIC=mobile.STATIC=STATIC
class Fixture(mobile.MobileFixture):
    def __init__(self,language,theme):
        super().__init__('backup',language,theme);self.validated=[]
    def handle(self,method,path,payload=None,query=''):
        if method=='POST' and path=='/api/restore/validate':
            self.validated.append(payload['archive'])
            self.operation.update(kind='RESTORE',phase='WAITING_FOR_PLEX_STOP',archive_identity='b'*64,
                validation_details={'archive':payload['archive'],'status':'VALID','sha256':'b'*64})
            return 202,{'accepted':True,'status_url':'/api/operation'}
        if method=='GET' and path=='/api/restore/readiness' and self.validated:
            return 200,{'ready':False,'archive':self.validated[-1],'reason':'STOP_PLEX_MANUALLY','plex':{'state':'RUNNING','available':True}}
        return super().handle(method,path,payload,query)
class HistoryFixture(mobile.MobileFixture):
    statuses = ('SUCCESS', 'FAILED', 'CANCELLED', 'INFO', 'WARNING', 'OTHER')

    def route(self, route):
        if urlsplit(route.request.url).path == '/api/history':
            route.fulfill(json=[{'id': index, 'kind':'BACKUP', 'status':status,
                'created':'2026-12-07T12:00:00Z'} for index,status in enumerate(self.statuses,1)])
        else:
            super().route(route)


def luminance(colour):
    channels = [int(colour[i:i+2],16)/255 for i in (1,3,5)]
    linear = [v/12.92 if v<=0.04045 else ((v+0.055)/1.055)**2.4 for v in channels]
    return sum(v*weight for v,weight in zip(linear,(0.2126,0.7152,0.0722)))


def verify_history_styles(browser):
    for language in ('en','pl'):
        for theme,scheme in (('light','light'),('dark','dark'),('system','light'),('system','dark')):
            page = browser.new_page(color_scheme=scheme,viewport={'width':390,'height':844})
            page.route('**/*',HistoryFixture('backup',language,theme).route)
            page.goto(execution.ORIGIN)
            page.get_by_role('tab',name='History' if language=='en' else 'Historia',exact=True).click()
            badges=page.locator('.pcc-event-status')
            expect(badges).to_have_count(len(HistoryFixture.statuses))
            expect(page.locator('[data-total]')).to_have_text('6')
            expect(page.locator('[data-cancelled]')).to_have_text('1')
            expect(page.locator('[data-success]')).to_have_text('1')
            expect(page.locator('[data-failed]')).to_have_text('1')
            expect(badges.locator('xpath=../..').first).to_be_visible()
            expect(page.locator('[data-status=CANCELLED]')).to_have_text('CANCELLED' if language=='en' else 'ANULOWANO')
            styles=badges.evaluate_all("""badges => {
                const canvas=document.createElement('canvas').getContext('2d');
                const normalise=color=>{canvas.fillStyle=color; return canvas.fillStyle;};
                return Object.fromEntries(badges.map(el=>{
                    const cs=getComputedStyle(el);
                    return [el.dataset.status, {text:normalise(cs.color), bg:normalise(cs.backgroundColor),
                        border:cs.boxShadow, metrics:[cs.borderRadius,cs.padding,cs.fontSize,cs.fontFamily]}];
                }));
            }""")
            assert styles['SUCCESS']['text']=='#15b716'
            assert styles['FAILED']['text']=='#f70607'
            ref=styles['CANCELLED']
            assert ref['text']==('#ffdc76' if scheme=='dark' else '#705000'), styles
            assert 'inset' in ref['border'] and ref['metrics'][0]=='20px', styles
            assert all(style['metrics']==ref['metrics'] for style in styles.values()), styles
            assert all(styles[status]==ref for status in ('INFO','WARNING','OTHER')), styles
            lo,hi=sorted((luminance(ref['text']),luminance(ref['bg'])))
            assert (hi+0.05)/(lo+0.05)>=4.5
            page.close()


with sync_playwright() as p:
    engine=os.environ.get('PCC_TEST_BROWSER','chromium')
    browser=p.chromium.launch(channel='msedge') if engine=='msedge' else getattr(p,engine).launch()
    for language in ('en','pl'):
        for theme in ('light','dark'):
            fixture=Fixture(language,theme)
            page=browser.new_page(viewport={'width':1920,'height':1080})
            page.route('**/*',fixture.route);page.goto(execution.ORIGIN)
            backup='Backup' if language=='en' else 'Kopia zapasowa'
            restore='Restore' if language=='en' else 'Przywracanie'
            page.get_by_role('tab',name=backup,exact=True).click()
            page.get_by_role('tab',name=restore,exact=True).click()
            expect(page.locator('[data-panel=restore] .pcc-archive-row')).to_have_count(1)
            new=dict(fixture.rows[0],name='PlexConfig_newest.tar.gz',inode='150')
            fixture.rows.append(new)
            page.get_by_role('tab',name=backup,exact=True).click();page.locator('[data-refresh]').click()
            expect(page.locator('[data-panel=restore] .pcc-archive-row')).to_have_count(2)
            page.get_by_role('tab',name=restore,exact=True).click()
            # User deleted all older archives; refresh must reconcile both lists.
            fixture.rows=[new];page.locator('[data-restore-action=refresh]').click()
            expect(page.locator('[data-panel=backup] .pcc-archive-row')).to_have_count(1)
            expect(page.locator('[data-panel=restore] .pcc-archive-row')).to_have_count(1)
            page.locator('input[name=restore-archive]').check()
            page.locator('[data-restore-action=validate]').click()
            page.wait_for_function("document.querySelector('[data-panel=restore] .pcc-archive-card').hidden")
            assert fixture.validated==[new['name']],fixture.validated
            page.close()
    verify_history_styles(browser)
    browser.close()
print('Native QNAP lists refresh in both directions; validation POST contains the only selected newest archive: PASS')
