"""Verify the built first-run page without communicating with a NAS."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

static=Path(os.environ['PCC_STATIC']).resolve()
page_html=static.parents[1]/'deploy/qnap/qpkg/setup.html'
browser_type=os.environ.get('PCC_TEST_BROWSER','chromium')
url='https://pcc-setup.invalid/'
with sync_playwright() as p:
    browser=p.chromium.launch(channel='msedge') if browser_type=='msedge' else getattr(p,browser_type).launch()
    page=browser.new_page()
    posted=[]
    page.route(url+'**',lambda route: (posted.append(route.request.post_data_json),route.fulfill(status=400,json={'error':'Backend detail'})) if route.request.method=='POST' else route.fulfill(content_type='text/html',body=page_html.read_text()))
    page.goto(url+'#setup=fixture-only')
    expect(page.get_by_role('heading')).to_have_text('Pierwsza konfiguracja')
    expect(page.locator('#language option')).to_have_text(['Polski','Angielski'])
    page.locator('#language').select_option('en')
    expect(page.get_by_role('heading')).to_have_text('First-run setup')
    expect(page.locator('#language option')).to_have_text(['Polish','English'])
    expect(page.locator('html')).to_have_attribute('lang','en')
    expect(page.get_by_text('Hasło panelu',exact=True)).to_have_count(0)
    page.get_by_role('button').click()
    expect(page.locator('#result')).to_have_text('Enter a panel password.')
    page.locator('#password').fill('fixture')
    page.locator('#confirmation').fill('different')
    page.get_by_role('button').click()
    expect(page.locator('#result')).to_have_text('Passwords do not match.')
    page.locator('#language').select_option('pl')
    expect(page.locator('#result')).to_have_text('Hasła nie są identyczne.')
    assert not posted
    page.locator('#confirmation').fill('fixture')
    page.get_by_role('button').click()
    expect(page.locator('#result')).to_contain_text('Nie udało się zapisać ustawień.')
    assert len(posted)==1 and posted[0]['language']=='pl'
    page.close()
    browser.close()
