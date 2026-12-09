"""Measure both shipped progress styles in native desktop Safari on a loopback fixture."""
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from PIL import Image, ImageCms, ImageColor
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


def rendered_element(driver, element, output=None):
    driver.execute_async_script('const done=arguments[0]; requestAnimationFrame(()=>requestAnimationFrame(done));')
    width, height = driver.execute_script("""const rect=arguments[0].getBoundingClientRect();
        return [rect.width,rect.height];""", element)
    image = Image.open(io.BytesIO(element.screenshot_as_png))
    profile = image.info.get('icc_profile')
    if profile:
        image = ImageCms.profileToProfile(image, io.BytesIO(profile), ImageCms.createProfile('sRGB'), outputMode='RGB')
    else:
        image = image.convert('RGB')
    assert abs(image.height / image.width - height / width) <= 2 / width, (image.size, width, height)
    if output:
        image.save(output)
    return image.resize((round(width), round(height)), Image.Resampling.BOX)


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
                    driver.execute_script('arguments[0].value=arguments[1]', bar, value)
                    target = output/f'{width}-{theme}-{language}-{value}.png'
                    image = rendered_element(driver,bar,target)
                    w,h = image.size
                    assert h == 16, (width, theme, value, image.size)
                    for column, expected, section in ((round(w*value/200),accent,'fill'),
                                                      (round(w*(100+value)/200),track,'track')):
                        pixels = [image.getpixel((column,y)) for y in range(h)]
                        assert all(fixture.same(color,expected) for color in pixels), (width,theme,value,section,expected,pixels)
                driver.execute_script("""const bar=arguments[0]; bar.removeAttribute('value');
                    const style=document.createElement('style');
                    style.textContent='.pcc-stage-progress::after{animation-play-state:paused!important;animation-delay:-1.5s!important}';
                    document.head.append(style);""",bars[3])
                image = rendered_element(driver,bars[3],output/f'{width}-{theme}-{language}-animated.png')
                w,h=image.size
                assert h == 16 and any(all(fixture.same(image.getpixel((column,row)),accent)
                                           for row in range(16)) for column in range(w)), (width,theme,image.size,'animation')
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
