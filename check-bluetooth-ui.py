#!/usr/bin/env python3
"""Exercise the real BLE browser transport with a simulated GATT peripheral."""
import sys
import os
sys.path.insert(0,"/usr/lib/python3/dist-packages")
from playwright.sync_api import sync_playwright
from server import TOKEN_FILE

mock="""(() => {
  const state = window.bleTest = {packets:[],chunks:[],httpEvents:0,buffer:'',reply:{},busy:false,reads:0,motion:0};
  const device = new EventTarget(); device.name='Phone Remote';
  const writer = {async writeValueWithResponse(bytes) {
    if(state.busy) throw Error('Concurrent GATT writes');
    state.busy=true;
    await new Promise(r=>setTimeout(r,1));
    state.chunks.push(bytes.length);
    state.buffer+=new TextDecoder().decode(bytes);
    if(state.buffer.includes('\\n')) {
      const packet=JSON.parse(state.buffer.trim()); state.buffer=''; state.packets.push(packet);
      state.reply={ok:true,seq:packet[0]};
      if(packet[1]==='a') Object.assign(state.reply,{chunk:20,screen:{width:2560,height:1440},fast_motion:!state.compatibility});
    }
    state.busy=false;
  }};
  const reader={async readValue() {state.reads++; const a=new TextEncoder().encode(JSON.stringify(state.reply));
    if(state.dropOnAuth && state.reply.seq===0) device.gatt.disconnect();
    return new DataView(a.buffer);}};
  const motion={properties:{writeWithoutResponse:true},async writeValueWithoutResponse(bytes) {
    const frame=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    if(state.busy) throw Error('Concurrent GATT writes');
    state.busy=true; await new Promise(r=>setTimeout(r,1));
    state.motion++; state.chunks.push(frame.byteLength);
    const kind=frame.getUint8(1), seq=frame.getUint32(2,true);
    let fields;
    if(kind===1) fields=['m',frame.getInt16(6,true),frame.getInt16(8,true)];
    if(kind===2) fields=['p',frame.getUint16(6,true),frame.getUint16(8,true)];
    if(kind===3) fields=['s',frame.getInt16(6,true)];
    state.packets.push([seq,...fields]); state.reply={ok:true,seq};
    state.busy=false;
  }};
  device.gatt={connected:false,async connect(){this.connected=true;return this;},
    async getPrimaryService(){return {async getCharacteristic(uuid){return uuid.includes('0004-')?motion:(uuid.includes('0002-')?writer:reader);}};},
    disconnect(){this.connected=false;device.dispatchEvent(new Event('gattserverdisconnected'));}};
  state.device=device;
  Object.defineProperty(navigator,'bluetooth',{configurable:true,value:{async requestDevice(){return device;}}});
})();"""

with sync_playwright() as p:
    browser=p.chromium.launch(**({"executable_path":os.environ["PHONE_REMOTE_CHROMIUM"]} if os.environ.get("PHONE_REMOTE_CHROMIUM") else {}),headless=True)
    context=browser.new_context(**p.devices['iPhone 13'])
    context.add_init_script(mock)
    page=context.new_page(); errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    def unexpected(route):
        page.evaluate('() => bleTest.httpEvents++')
        route.fulfill(status=500,body='{"ok":false}')
    context.route('**/event',unexpected)
    # Simulated failures must not look like phone failures in the live journal.
    context.route('**/diagnostic',lambda route:route.fulfill(status=204,body=''))
    url=os.environ.get('PHONE_REMOTE_TEST_BASE_URL','http://127.0.0.1:8765')+'/remote.html?token='+TOKEN_FILE.read_text().strip()+'&test=1'
    page.goto(url)
    page.wait_for_function("() => document.querySelector('#status').className==='ok'")
    page.locator('#bluetooth-connect').tap()
    page.wait_for_function("() => phoneRemoteTest.activeTransport==='ble'")
    assert 'Low latency' in page.locator('#transport-label').inner_text()
    context.set_offline(True)
    reads=page.evaluate('() => bleTest.reads')
    page.evaluate("""() => {
      const pad=document.querySelector('#pad');
      const a=new Touch({identifier:1,target:pad,clientX:100,clientY:100});
      const b=new Touch({identifier:1,target:pad,clientX:125,clientY:110});
      pad.dispatchEvent(new TouchEvent('touchstart',{touches:[a],cancelable:true}));
      pad.dispatchEvent(new TouchEvent('touchmove',{touches:[b],cancelable:true}));
      pad.dispatchEvent(new TouchEvent('touchend',{touches:[],cancelable:true}));
    }""")
    page.wait_for_function('() => !phoneRemoteTest.sending && phoneRemoteTest.pending===0')
    assert page.evaluate('() => bleTest.reads')==reads
    assert page.evaluate('() => bleTest.motion')>=1
    page.locator('[data-click="right"]').tap()
    page.locator('#typebox').fill('teh')
    page.locator('#typebox').fill('the')
    page.locator('#typebox').fill('the '+'x'*300)
    page.locator('[data-key="enter"]').tap()
    page.evaluate("""() => {
      const pad=document.querySelector('#pad');
      const t=new Touch({identifier:1,target:pad,clientX:100,clientY:100});
      pad.dispatchEvent(new TouchEvent('touchstart',{touches:[t],cancelable:true}));
    }""")
    page.wait_for_timeout(520)
    page.evaluate("""() => {
      const pad=document.querySelector('#pad');
      const t=new Touch({identifier:1,target:pad,clientX:130,clientY:120});
      pad.dispatchEvent(new TouchEvent('touchmove',{touches:[t],cancelable:true}));
      pad.dispatchEvent(new TouchEvent('touchend',{touches:[],cancelable:true}));
    }""")
    page.wait_for_function('() => !phoneRemoteTest.sending && phoneRemoteTest.pending===0')
    packets=page.evaluate('() => bleTest.packets.map(p=>p.slice(1))')
    assert ['c','right'] in packets and ['t','teh'] in packets
    assert ['e',2,'he'] in packets
    assert any(p[0]=='m' for p in packets) and any(p[:2]==['d','start'] for p in packets) and any(p[:2]==['d','end'] for p in packets)
    assert page.evaluate('() => bleTest.httpEvents')==0
    assert page.evaluate('() => Math.max(...bleTest.chunks)')<=20
    # Emergency releases also use the BLE channel while the network is offline.
    page.evaluate("() => phoneRemoteTest.startDrag('pad')")
    page.wait_for_function('() => !phoneRemoteTest.sending && phoneRemoteTest.pending===0')
    page.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
    page.wait_for_timeout(150)
    assert page.evaluate("() => bleTest.packets.at(-1)[1]==='d' && bleTest.packets.at(-1)[2]==='end'")
    page.evaluate('() => bleTest.device.gatt.disconnect()')
    page.locator('[data-key="enter"]').tap()
    page.wait_for_function("() => document.querySelector('#status').className==='bad'")
    assert page.evaluate('() => bleTest.httpEvents')==0
    assert not errors,errors
    context.set_offline(False)
    page.locator('#use-wifi').tap()
    assert page.evaluate('() => phoneRemoteTest.activeTransport')=='http'
    # A link lost during authentication must never be reported as connected.
    page.evaluate('() => { bleTest.compatibility=true; bleTest.dropOnAuth=true; }')
    page.locator('#bluetooth-connect').tap()
    page.wait_for_function("() => document.querySelector('#status').textContent.includes('encrypted authentication:')")
    assert page.evaluate('() => phoneRemoteTest.activeTransport')=='http'
    # Distinguish discovery failures from pairing/token failures in the UI.
    page.evaluate("() => {bleTest.dropOnAuth=false; bleTest.device.gatt.getPrimaryService=async()=>{throw Error('Discovery failed');};}")
    page.locator('#bluetooth-connect').tap()
    page.wait_for_function("() => document.querySelector('#status').textContent.includes('service discovery: Discovery failed')")
    assert page.evaluate('() => phoneRemoteTest.activeTransport')=='http'
    browser.close()
print('PASS: HTTPS loading, negotiated low-latency motion without reads, reliable controls, typing corrections, dragging, offline operation, emergency release, no silent Wi-Fi fallback, setup disconnect rejection, and staged discovery errors')
