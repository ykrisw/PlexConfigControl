"""Measure both shipped progress styles in native desktop Safari on a loopback fixture."""
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from PIL import Image, ImageColor
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

import progress_pixels_e2e as fixture


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        fixture.route(SimpleNamespace(request=SimpleNamespace(url=fixture.ORIGIN+self.path),
                                     fulfill=self.fulfill, abort=lambda: self.send_error(404)))

    def fulfill(self, *, content_type, body):
        content = body.encode()
        self.send_response(200)
        self.send_header('Content-Type', content_type+'; charset=utf-8')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def screenshot(driver):
    image = Image.open(io.BytesIO(driver.get_screenshot_as_png())).convert('RGB')
    width, height = driver.execute_script('return [window.innerWidth,window.innerHeight]')
    return image.resize((width, height), Image.Resampling.BOX)


def check(driver, url, output):
    output.mkdir(parents=True, exist_ok=True)
    wait = WebDriverWait(driver, 10)
    for width in (1100, 820, 390):
        driver.set_window_size(width, 950)
        for theme in ('light', 'dark'):
            accent = ImageColor.getrgb('#ff6715' if theme == 'light' else '#ffbf00')
            track = ImageColor.getrgb('#a5adb6' if theme == 'light' else '#435268')
            for language in ('pl', 'en'):
                driver.get(url)
                wait.until(lambda browser: browser.execute_script('return typeof renderPcc === "function"'))
                driver.execute_script('renderPcc(arguments[0])', dict(stages=fixture.STAGES, theme=theme, language=language))
                bars = driver.find_elements(By.CSS_SELECTOR, 'main progress')
                for bar, value in zip(bars, (10, 50, 90)):
                    x, y, w, h = driver.execute_script('''arguments[0].value=arguments[1];
                        const r=arguments[0].getBoundingClientRect(); return [r.x,r.y,r.width,r.height]''', bar, value)
                    image = screenshot(driver)
                    assert h == 16, (width, theme, value, h)
                    for offset in range(16):
                        assert fixture.same(image.getpixel((round(x+w*value/200),round(y)+offset)),accent), (width,theme,value,'fill',offset)
                        assert fixture.same(image.getpixel((round(x+w*(100+value)/200),round(y)+offset)),track), (width,theme,value,'track',offset)
                x, y, w, h = driver.execute_script('''const bar=arguments[0]; bar.removeAttribute('value');
                    const style=document.createElement('style');
                    style.textContent='.pcc-stage-progress::after{animation-play-state:paused!important;animation-delay:-1.5s!important}';
                    document.head.append(style); const r=bar.getBoundingClientRect(); return [r.x,r.y,r.width,r.height];''',bars[3])
                image = screenshot(driver)
                assert h == 16 and any(all(fixture.same(image.getpixel((column,round(y)+row)),accent)
                                           for row in range(16)) for column in range(round(x),round(x+w)))
                wait.until(lambda browser: int(browser.find_element(By.CSS_SELECTOR,'main section p').text.rsplit(':',1)[-1]) > 0)
                driver.save_screenshot(str(output/f'{width}-{theme}-{language}.png'))
    print('Safari: 36 rendered determinate checks and 12 rendered animated checks; timer advanced —', output.name)


def main():
    here = Path.cwd()
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with webdriver.Safari() as driver:
                url = f'http://localhost:{server.server_port}/'
                for platform, static in (('TrueNAS',here/'plexconfigcontrol/static'),
                                         ('QNAP',here/'.safari-qnap-source/plexconfigcontrol/static')):
                    fixture.STATIC = static
                    check(driver,url,here/'dist/browser-screenshots/safari'/platform)
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        message = ' '.join(str(error).splitlines())[:500]
        print(f'::error title=Safari progress fixture::{type(error).__name__}: {message}', flush=True)
        raise
