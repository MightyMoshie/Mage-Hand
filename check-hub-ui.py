#!/usr/bin/env python3
"""Browser checks against the dry-run server and fake Litra CLI from smoke-ui.py."""
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import sync_playwright
from server import TOKEN_FILE

base=os.environ['PHONE_REMOTE_TEST_BASE_URL']
token=TOKEN_FILE.read_text().strip()
with sync_playwright() as p:
    launch={'headless':True}
    if os.environ.get('PHONE_REMOTE_CHROMIUM'):
        launch['executable_path']=os.environ['PHONE_REMOTE_CHROMIUM']
    browser=p.chromium.launch(**launch)
    context=browser.new_context(**p.devices['iPhone 13'])
    status={'ok':True,'available':True,'status':'Power: Off\nBrightness: 30% (140 lm)\nTemperature: 2700K'}
    context.route('**/devices/*/status',lambda route:route.fulfill(json=status))
    context.route('**/light/status',lambda route:route.fulfill(json=status))
    context.add_init_script("var token='native token'; var gridEl='native grid';")
    page=context.new_page(); errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    page.goto(base+'/?token='+token)
    page.wait_for_function("() => document.querySelector('#status').className==='ok'")
    page.locator('#add-tile').tap()
    page.locator('#scan').tap()
    page.locator('#results .result button').first.wait_for()
    assert 'aa:bb:cc:dd:ee:ff' in page.locator('#results').inner_text()
    assert 'Serial Number:' not in page.locator('#results').inner_text()
    page.locator('#results .result button').first.tap()
    tile=page.locator('#grid div.tile').filter(has=page.locator('h2',has_text='Litra Beam'))
    page.wait_for_function("() => document.querySelectorAll('#grid div.tile').length===1")
    page.wait_for_function("() => document.querySelector('input[data-light-field=brightness]').value==='30'")
    assert tile.locator('input[data-light-field=temperature_k]').input_value()=='2700'
    with page.expect_response(lambda r:r.url.endswith('/command')) as response:
        tile.get_by_role('button',name='On',exact=True).tap()
    assert response.value.status==200
    with page.expect_response(lambda r:r.url.endswith('/command')) as response:
        tile.locator('input[type=range]').first.evaluate("el => {el.value=35;el.dispatchEvent(new Event('input'));el.dispatchEvent(new Event('change'));}")
    assert response.value.status==200
    # Names from discovery/registry remain text even when they contain markup.
    result=context.request.post(base+'/devices',headers={'X-Remote-Token':token},
        data={'kind':'ble','name':'<img src=x onerror="window.hubXss=1">','address':'AA:BB'})
    assert result.status==201
    page.reload(); page.get_by_text('No driver yet',exact=False).wait_for()
    assert page.locator('#grid img').count()==0 and page.evaluate('window.hubXss') is None
    page.get_by_role('link',name='This PC',exact=False).tap()
    page.locator('#pad').wait_for()
    assert parse_qs(urlsplit(page.url).query)['token']==[token]
    page.locator('#light').wait_for(state='visible')
    page.wait_for_function("() => document.querySelector('#brightness').value==='30'")
    assert page.locator('#temp').input_value()=='2700'
    with page.expect_response(lambda r:r.url.endswith('/light')) as response:
        page.locator('#light-on').tap()
    assert response.value.status==200
    with page.expect_response(lambda r:r.url.endswith('/light')) as response:
        page.locator('#temp').evaluate("el => {el.value=4300;el.dispatchEvent(new Event('change'));}")
    assert response.value.status==200
    page.locator('#hub-link').tap()
    page.locator('#add-tile').wait_for()
    assert parse_qs(urlsplit(page.url).query)['token']==[token]
    assert not errors,errors
    browser.close()
log=Path(os.environ['PHONE_REMOTE_TEST_STUB_LOG']).read_text()
assert '-device aa:bb:cc:dd:ee:ff -brightness 35' in log
assert '-temperature 4300' in log
print('PASS: hub discovery/add, serial parsing, light commands, escaped names, browser globals, preserved remote controls, and token-preserving navigation')
