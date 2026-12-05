#!/usr/bin/env python3
"""Exercise every mobile control; intercept events to protect the desktop."""
import sys
import os
import math
sys.path.insert(0, "/usr/lib/python3/dist-packages")
from playwright.sync_api import sync_playwright
from server import TOKEN_FILE, tailnet_ip

events = []
reject_next = False


def record(route):
    global reject_next
    events.append(route.request.post_data_json)
    if reject_next:
        reject_next = False
        route.fulfill(status=500, content_type="application/json", body='{"ok":false}')
    else:
        route.fulfill(status=200, content_type="application/json", body='{"ok":true}')


with sync_playwright() as p:
    browser = p.chromium.launch(
        **({"executable_path":os.environ["PHONE_REMOTE_CHROMIUM"]} if os.environ.get("PHONE_REMOTE_CHROMIUM") else {}),
        headless=True)
    context = browser.new_context(**p.devices["iPhone 13"])
    context.add_init_script("localStorage.setItem('phone-remote-pointer', 'screen'); var bluetooth = 'native bridge'; var token = 'native token'; var pending = 'native queue';")
    context.route("**/event", record)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    origin = os.environ.get("PHONE_REMOTE_TEST_BASE_URL", f"http://{tailnet_ip()}:8765")
    page.goto(origin + "/remote.html?token=" + TOKEN_FILE.read_text().strip()+"&test=1")
    page.wait_for_function("() => document.querySelector('#status').className==='ok'")
    assert page.locator('#pointer-mode').input_value() == 'relative'
    screen_width, screen_height = page.evaluate('() => [phoneRemoteTest.desktopSize.width, phoneRemoteTest.desktopSize.height]')

    def open_settings():
        if not page.locator('#settings-dialog').is_visible():
            page.locator('#settings-button').tap()
            assert page.evaluate('() => document.activeElement.id') == 'settings-title'

    def close_settings():
        if page.locator('#settings-dialog').is_visible():
            page.locator('#settings-close').tap()

    def setting(selector, value):
        open_settings()
        control = page.locator(selector)
        if selector == '#touchpad-dpi':
            control.evaluate("(el, value) => { el.value = value; el.dispatchEvent(new Event('input', {bubbles:true})); }", str(value))
        else:
            control.select_option(value)
        close_settings()

    def settled():
        page.wait_for_function("() => !phoneRemoteTest.sending && phoneRemoteTest.pending === 0")

    def expect(expected):
        settled()
        assert events == expected, (events, expected)
        events.clear()

    def touch(kind, points):
        page.evaluate("""({kind, points}) => {
          const pad = document.querySelector('#pad');
          const touches = points.map(([id,x,y]) => new Touch({identifier:id, target:pad, clientX:x, clientY:y}));
          pad.dispatchEvent(new TouchEvent(kind, {touches, cancelable:true}));
        }""", {"kind": kind, "points": points})

    def screen_move(dx, dy, sensitivity=1):
        bounds = page.locator('#pad').bounding_box()
        return {"type": "move", "dx": math.trunc(dx * (screen_width-1) / bounds['width'] * sensitivity),
                "dy": math.trunc(dy * (screen_height-1) / bounds['height'] * sensitivity)}

    # The new strip is large enough to touch, sits on the requested side,
    # and receives real browser-generated pointer/touch events.
    rail = page.locator('#scroll-strip')
    bounds, pad_bounds = rail.bounding_box(), page.locator('#pad').bounding_box()
    assert bounds['width'] >= 44
    assert bounds['x'] + bounds['width'] <= pad_bounds['x']
    assert abs(bounds['height'] - pad_bounds['height']) < 2
    assert page.locator('#settings-dialog').is_visible() is False
    await_touch = context.new_cdp_session(page)

    def rail_touch(kind, x=None, y=None):
        points = [] if kind in ('touchEnd', 'touchCancel') else [{'x':x, 'y':y, 'id':41}]
        await_touch.send('Input.dispatchTouchEvent', {'type':kind, 'touchPoints':points})

    def scroll_swipe(dy, cross=False):
        bounds = rail.bounding_box()
        x, y = bounds['x'] + bounds['width']/2, bounds['y'] + bounds['height']/2
        rail_touch('touchStart', x, y)
        assert 'active' in (rail.get_attribute('class') or '')
        rail_touch('touchMove', x + (90 if cross else 0), y + dy/2)
        rail_touch('touchMove', x + (120 if cross else 0), y + dy)
        rail_touch('touchEnd')
        settled()
        assert events and all(e['type'] == 'scroll' for e in events), events
        assert sum(e['dy'] for e in events) == dy, events
        events.clear()
        assert 'active' not in (rail.get_attribute('class') or '')

    rail.tap()
    expect([])
    for dy in (48, -48):
        scroll_swipe(dy)
    scroll_swipe(48, cross=True)
    bounds = rail.bounding_box()
    rail_touch('touchStart', bounds['x']+20, bounds['y']+40)
    rail_touch('touchCancel')
    expect([])
    assert 'active' not in (rail.get_attribute('class') or '')
    # The track also supports keyboard scrolling without moving the PC cursor.
    rail.focus()
    rail.press('ArrowDown')
    expect([{'type':'scroll', 'dy':48}])
    rail.press('ArrowUp')
    expect([{'type':'scroll', 'dy':-48}])
    print('PASS: one-finger scroll in both directions, pointer capture across pad, cancellation, and no stray clicks/movement')

    for percent in (50, 100, 200):
        setting('#touchpad-dpi', percent)
        touch('touchstart', [[1,100,100]])
        touch('touchmove', [[1,125,110]])
        touch('touchend', [])
        expect([screen_move(25,10,percent/100)])
    setting('#scroll-side', 'right')
    bounds, pad_bounds = rail.bounding_box(), page.locator('#pad').bounding_box()
    assert bounds['x'] >= pad_bounds['x'] + pad_bounds['width']
    scroll_swipe(-48)
    page.reload()
    page.wait_for_function("() => document.querySelector('#status').className==='ok'")
    assert page.locator('#touchpad-dpi').input_value() == '200'
    assert page.locator('#scroll-side').input_value() == 'right'
    assert page.locator('#pointer-mode').input_value() == 'relative'
    open_settings()
    page.locator('#settings-dialog').screenshot(path='/tmp/phone-remote-settings.png')
    page.locator('#settings-dialog').press('Escape')
    assert not page.locator('#settings-dialog').is_visible()
    expect([])
    setting('#touchpad-dpi', 100)
    setting('#scroll-side', 'left')
    print('PASS: sensitivity changes actual movement, left/right placement, saved preferences, and settings dismissal')

    # Use real touchscreen taps, rather than mouse clicks, on every button.
    expected = []
    for key in ("escape", "tab", "enter", "left", "up", "down", "right"):
        page.locator(f'[data-key="{key}"]').tap()
        expected.append({"type": "key", "key": key})
    for button in ("left", "middle", "right"):
        page.locator(f'[data-click="{button}"]').tap()
        if button == "left":
            settled()
            session = events[-2]["id"]
            expected.extend([{"type": "drag", "action": "start", "id": session},
                             {"type": "drag", "action": "end", "id": session}])
        else:
            expected.append({"type": "click", "button": button})
    expect(expected)
    assert page.locator('[data-key="backspace"]').count() == 0
    print("PASS: every on-screen button via touch")

    box = page.locator("#typebox")
    box.tap()
    box.fill("Hello!")
    box.press("Backspace")
    box.press("Backspace")
    box.press("Enter")
    expect([{"type": "type", "text": "Hello!"},
            {"type": "edit", "remove": 1, "text": ""},
            {"type": "edit", "remove": 1, "text": ""},
            {"type": "key", "key": "enter"}])
    # iOS-style virtual keyboard deletion, plus a noncancelable input fallback.
    page.evaluate("""() => {
      const box = document.querySelector('#typebox');
      if (box.value !== '\\u200b' || box.selectionStart !== 1) throw new Error('Missing delete sentinel');
      for (let i=0; i<3; i++) {
        const e = new InputEvent('beforeinput', {inputType:'deleteContentBackward', cancelable:true});
        box.dispatchEvent(e);
        if (!e.defaultPrevented) throw new Error('Delete was not handled');
      }
      box.value = '';
      box.dispatchEvent(new InputEvent('input', {inputType:'deleteContentBackward'}));
    }""")
    expect([{"type": "key", "key": "backspace"}] * 4)
    box.fill("again")
    expect([{"type": "type", "text": "again"}])
    print("PASS: typing, keyboard Enter, repeated keyboard Backspace, iOS beforeinput, and fallback")
    page.locator('#clear-typing').tap()
    expect([])
    assert box.get_attribute('autocorrect') == 'on'
    assert box.get_attribute('spellcheck') == 'true'
    box.fill('teh')
    page.evaluate("""() => {
      const box = document.querySelector('#typebox');
      box.value = '\\u200bthe ';
      box.dispatchEvent(new InputEvent('input', {inputType:'insertReplacementText', data:'the '}));
      box.dispatchEvent(new InputEvent('input', {inputType:'insertReplacementText', data:'the '}));
    }""")
    box.fill('the cat')
    box.fill('the cats')
    expect([{"type": "type", "text": "teh"},
            {"type": "edit", "remove": 2, "text": "he "},
            {"type": "type", "text": "cat"},
            {"type": "type", "text": "s"}])
    assert box.input_value() == '\u200bthe cats'
    page.evaluate("""() => {
      const box = document.querySelector('#typebox');
      box.value = '\\u200bthe ';
      box.dispatchEvent(new InputEvent('input', {inputType:'deleteWordBackward'}));
    }""")
    expect([{"type": "edit", "remove": 4, "text": ""}])
    page.locator('#clear-typing').tap()
    page.evaluate("""() => {
      const box = document.querySelector('#typebox');
      box.dispatchEvent(new CompositionEvent('compositionstart'));
      box.value = '\\u200bcafé';
      box.dispatchEvent(new InputEvent('input', {isComposing:true}));
      box.dispatchEvent(new CompositionEvent('compositionend'));
      box.dispatchEvent(new InputEvent('input', {inputType:'insertCompositionText'}));
    }""")
    expect([{"type": "type", "text": "cafe"}])
    page.locator('#clear-typing').tap()
    box.fill('a' * 1500)
    expect([{"type": "type", "text": "a" * 1024}, {"type": "type", "text": "a" * 476}])
    assert len(box.input_value()) == 257
    print('PASS: native prediction attributes, autocorrection without duplication, word deletion, composition, and long paste')

    # A slower tap should still click. No click after movement or cancellation.
    touch("touchstart", [[1,100,100]])
    page.wait_for_timeout(300)
    touch("touchend", [])
    expect([{"type": "click", "button": "left"}])
    touch("touchstart", [[1,100,100]])
    for x in (100.25,100.5,100.75,101):
        touch("touchmove", [[1,x,100]])
    touch("touchcancel", [])
    expect([])
    touch("touchstart", [[1,100,100]])
    touch("touchmove", [[1,125,110]])
    touch("touchend", [])
    expect([screen_move(25, 10)])
    # Taps at unrelated locations, including small finger jitter, never move
    # the cursor; a full pad-width/height stroke retains screen-sized reach.
    for x, y in ((40, 50), (300, 220)):
        touch('touchstart', [[1,x,y]])
        expect([])
        touch('touchmove', [[1,x+1,y+.5]])
        expect([])
        touch('touchend', [])
        expect([{"type":"click", "button":"left"}])
    bounds = page.locator('#pad').bounding_box()
    touch('touchstart', [[1,100,100]])
    touch('touchmove', [[1,100+bounds['width'],100+bounds['height']]])
    touch('touchend', [])
    settled()
    assert all(event['type'] == 'move' for event in events), events
    assert abs(sum(event['dx'] for event in events) - (screen_width-1)) <= 1, events
    assert abs(sum(event['dy'] for event in events) - (screen_height-1)) <= 1, events
    events.clear()
    print("PASS: taps and shaky taps stay in place, screen-scaled relative motion, and full-screen swipe reach")

    touch("touchstart", [[1,100,100]])
    touch("touchstart", [[1,100,100],[2,140,100]])
    touch("touchend", [[1,100,100]])
    touch("touchend", [])
    expect([{"type": "click", "button": "right"}])
    for dy in (48, -48):
        touch("touchstart", [[1,100,100],[2,140,100]])
        touch("touchmove", [[1,100,100+dy],[2,140,100+dy]])
        touch("touchend", [[1,100,100+dy]])
        touch("touchmove", [[1,120,100+dy]])
        touch("touchend", [])
        expect([{"type": "scroll", "dy": dy}])
    # A pinch must not turn into a right click because midpoint travel is zero.
    touch("touchstart", [[1,100,100],[2,140,100]])
    touch("touchmove", [[1,75,100],[2,165,100]])
    touch("touchend", [])
    expect([])
    print("PASS: two-finger tap, scrolling both ways, finger transitions, and no pinch click")

    # Long press starts a real held button; movement stays between down and up.
    touch("touchstart", [[1,100,100]])
    page.wait_for_timeout(520)
    settled()
    assert page.locator("#pad").get_attribute("class") == "dragging"
    session = events[0]["id"]
    touch("touchmove", [[1,130,115]])
    touch("touchend", [])
    expect([{"type": "drag", "action": "start", "id": session},
            screen_move(30, 15),
            {"type": "drag", "action": "end", "id": session}])
    assert page.locator("#pad").get_attribute("class") == ""
    # Cancellation and a second finger release a touchpad drag without a click.
    for ending in ("touchcancel", "second-finger"):
        touch("touchstart", [[1,100,100]])
        page.wait_for_timeout(520)
        settled()
        session = events[0]["id"]
        if ending == "touchcancel":
            touch("touchcancel", [])
        else:
            touch("touchstart", [[1,100,100],[2,140,100]])
            touch("touchend", [])
        expect([{"type": "drag", "action": "start", "id": session},
                {"type": "drag", "action": "end", "id": session}])

    # Keepalive protects a stationary hold longer than the lease renewal interval.
    touch("touchstart", [[1,100,100]])
    page.wait_for_timeout(1300)
    settled()
    session = events[0]["id"]
    touch("touchend", [])
    expect([{"type": "drag", "action": "start", "id": session},
            {"type": "drag", "action": "keepalive", "id": session},
            {"type": "drag", "action": "end", "id": session}])

    left = page.locator('[data-click="left"]')
    left.scroll_into_view_if_needed()
    bounds = left.bounding_box()
    page.mouse.move(bounds["x"] + bounds["width"]/2, bounds["y"] + bounds["height"]/2)
    page.mouse.down()
    settled()
    session = events[0]["id"]
    assert left.get_attribute("aria-pressed") == "true"
    # The button finger must not be counted as a second finger on the pad.
    page.evaluate("""() => {
      const pad = document.querySelector('#pad'), button = document.querySelector('[data-click="left"]');
      const held = new Touch({identifier:10,target:button,clientX:50,clientY:500});
      const a = new Touch({identifier:11,target:pad,clientX:100,clientY:100});
      const b = new Touch({identifier:11,target:pad,clientX:125,clientY:110});
      pad.dispatchEvent(new TouchEvent('touchstart',{touches:[held,a],cancelable:true}));
      pad.dispatchEvent(new TouchEvent('touchmove',{touches:[held,b],cancelable:true}));
      pad.dispatchEvent(new TouchEvent('touchend',{touches:[held],cancelable:true}));
    }""")
    page.mouse.up()
    expect([{"type": "drag", "action": "start", "id": session},
            screen_move(25, 10),
            {"type": "drag", "action": "end", "id": session}])
    assert left.get_attribute("aria-pressed") == "false"
    # Cancellation of a captured button pointer must release the button too.
    page.mouse.down()
    settled()
    session = events[0]["id"]
    page.evaluate("""() => {
      const b = document.querySelector('[data-click="left"]');
      b.dispatchEvent(new PointerEvent('pointercancel', {pointerId:phoneRemoteTest.leftPointer}));
    }""")
    page.mouse.up()
    expect([{"type": "drag", "action": "start", "id": session},
            {"type": "drag", "action": "end", "id": session}])

    # A failed request clears local hold state and attempts an emergency release.
    touch("touchstart", [[1,100,100]])
    page.wait_for_timeout(520)
    settled()
    session = events[0]["id"]

    reject_next = True
    touch("touchmove", [[1,120,100]])
    page.wait_for_function("() => document.querySelector('#status').className === 'bad'")
    page.wait_for_timeout(100)
    expect([{"type": "drag", "action": "start", "id": session},
            screen_move(20, 0),
            {"type": "drag", "action": "end", "id": session}])
    assert left.get_attribute("aria-pressed") == "false"
    touch("touchcancel", [])
    touch("touchstart", [[1,100,100]])
    page.wait_for_timeout(520)
    settled()
    session = events[0]["id"]
    page.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
    page.wait_for_timeout(100)
    expect([{"type": "drag", "action": "start", "id": session},
            {"type": "drag", "action": "end", "id": session}])
    print("PASS: hold-to-drag, button-and-pad drag, heartbeat, cancellation, and page-close release")

    # Opening settings while dragging must release the desktop button first.
    touch('touchstart', [[1,100,100]])
    page.wait_for_timeout(520)
    settled()
    session = events[0]['id']
    open_settings()
    expect([{'type':'drag', 'action':'start', 'id':session},
            {'type':'drag', 'action':'end', 'id':session}])
    close_settings()
    setting('#pointer-mode', 'screen')
    open_settings()
    assert page.locator('#touchpad-dpi').is_disabled()
    close_settings()
    assert page.locator('#screen-size').inner_text() == f'{screen_width} × {screen_height}'
    bounds = page.locator('#pad').bounding_box()
    assert abs(bounds['width'] / bounds['height'] - screen_width/screen_height) < .02
    x, y, w, h = bounds['x'], bounds['y'], bounds['width'], bounds['height']
    touch('touchstart', [[1,x,y]])
    touch('touchmove', [[1,x+w+20,y+h+20]])
    touch('touchend', [])
    settled()
    assert events[0] == {"type":"position", "x":0, "y":0}, events
    assert events[-1] == {"type":"position", "x":65535, "y":65535}, events
    assert all(event['type'] == 'position' for event in events)
    events.clear()
    touch('touchstart', [[1,x+w/2,y+h/2]])
    page.wait_for_timeout(520)
    settled()
    session = events[-1]['id']
    touch('touchmove', [[1,x+w,y+h]])
    touch('touchend', [])
    expect([{"type":"position", "x":32768, "y":32768},
            {"type":"drag", "action":"start", "id":session},
            {"type":"position", "x":65535, "y":65535},
            {"type":"drag", "action":"end", "id":session}])
    print('PASS: full-screen mapping, aspect ratio, edge clamping, and absolute dragging')
    scroll_swipe(48)

    setting('#pointer-mode', 'relative')
    page.reload()
    page.wait_for_function("() => document.querySelector('#status').className==='ok'")
    assert page.locator('#pointer-mode').input_value() == 'relative'
    assert page.locator("#pad").bounding_box()["height"] >= 140
    page.screenshot(path="/tmp/phone-remote-mobile.png", full_page=True)
    page.goto(origin + "/remote.html?token=invalid")
    page.wait_for_function("() => document.querySelector('#status').className === 'bad'")
    assert not errors, errors
    browser.close()
print("PASS: mobile layout, rejected token, and no JavaScript errors")
