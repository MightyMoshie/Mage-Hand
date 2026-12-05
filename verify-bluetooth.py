#!/usr/bin/python3
"""Protocol checks without injecting desktop input."""
import json
import struct
from ble_bridge import Protocol, Invalid, resolve_adapter


class Recorder:
    token="test-secret"
    def __init__(self): self.events=[]
    def call(self,event=None):
        if event is not None: self.events.append(event)
        return {"ok":True,"screen":{"width":2560,"height":1440}}


local=Recorder(); protocol=Protocol(local)
def packet(data,device="phone",split=7):
    encoded=(json.dumps(data,ensure_ascii=False)+"\n").encode()
    for offset in range(0,len(encoded),split): protocol.write(device,encoded[offset:offset+split],185)
    return json.loads(protocol.read(device))

assert not packet([1,"c","left"])["ok"] and not local.events
assert not packet([0,"a","wrong"])["ok"] and not local.events
assert packet([0,"a",local.token])["chunk"]==180
events=[([1,"m",2,-3],{"type":"move","dx":2,"dy":-3}),
        ([2,"p",65535,0],{"type":"position","x":65535,"y":0}),
        ([3,"s",48],{"type":"scroll","dy":48}),
        ([4,"c","left"],{"type":"click","button":"left"}),
        ([5,"k","enter"],{"type":"key","key":"enter"}),
        ([6,"t","Dictation café"],{"type":"type","text":"Dictation café"}),
        ([7,"e",2,"he"],{"type":"edit","remove":2,"text":"he"}),
        ([8,"d","start","dragtest"],{"type":"drag","action":"start","id":"dragtest"}),
        ([9,"d","keepalive","dragtest"],{"type":"drag","action":"keepalive","id":"dragtest"})]
for wire,event in events:
    assert packet(wire,split=1)["ok"]
    assert local.events[-1]==event
before=len(local.events)
assert packet(events[-1][0])["ok"] and len(local.events)==before
assert not packet([11,"c","left"])["ok"] and len(local.events)==before
assert not packet([10,"c","left"])["ok"]  # Failed sequence invalidates authorization.
protocol.disconnect("anotherphone")
assert len(local.events)==before
protocol.disconnect("phone")
assert local.events[-1]=={"type":"drag","action":"end","id":"dragtest"}
assert not packet([1,"s",48],device="phone")["ok"]
assert packet([0,"a",local.token],device="phone")["ok"]
assert not packet([1,"p",-1,0])["ok"]
try: protocol.write("overflow",b"x"*513)
except Invalid: pass
else: raise AssertionError("Oversized GATT write accepted")
print("PASS: fragmented UTF-8, token rejection, all event types, duplicate suppression, sequence errors, disconnect release, and input limits")

assert packet([0,'a',local.token])['fast_motion'] is False
assert not packet([1,'f'])['ok']
objects={'/org/bluez/hci0':{'org.bluez.Adapter1':{'Address':'11:22:33:44:55:66'}},
         '/org/bluez/hci3':{'org.bluez.Adapter1':{'Address':'8A:88:4B:82:57:53'}}}
assert resolve_adapter(objects,'8a:88:4b:82:57:53')[0]=='/org/bluez/hci3'
assert resolve_adapter(objects,'hci0')[0]=='/org/bluez/hci0'
try: resolve_adapter(objects,'AA:BB:CC:DD:EE:FF')
except ValueError: pass
else: raise AssertionError('Missing adapter silently accepted')
print('PASS: compatibility default rejects fast mode; MAC selection survives hci renumbering and fails closed if absent')

protocol=Protocol(local,allow_fast=True); local.events.clear()
assert packet([0,'a',local.token])['fast_motion']
try: protocol.motion('phone',struct.pack('<BBIhh',0xf1,1,1,10,20))
except Exception: pass
else: raise AssertionError('Fast mode used before negotiation')
assert packet([1,'f'])['ok']
protocol.motion('phone',struct.pack('<BBIhh',0xf1,1,2,-123,456))
assert local.events[-1]=={'type':'move','dx':-123,'dy':456}
before=len(local.events)
protocol.motion('phone',struct.pack('<BBIhh',0xf1,1,2,-123,456))
protocol.motion('phone',struct.pack('<BBIhh',0xf1,1,1,-123,456))
assert len(local.events)==before
protocol.motion('phone',struct.pack('<BBIHH',0xf1,2,4,65535,0))
protocol.motion('phone',struct.pack('<BBIh',0xf1,3,5,-48))
assert local.events[-2:]==[{'type':'position','x':65535,'y':0},{'type':'scroll','dy':-48}]
# Sequence gaps may represent lost motion; the next reliable click still works.
assert packet([8,'c','left'])['ok']
assert packet([9,'d','start','fastdrag'])['ok']
protocol.motion('phone',struct.pack('<BBIhh',0xf1,1,10,30,20))
assert packet([11,'d','end','fastdrag'])['ok']
assert local.events[-3:]==[{'type':'drag','action':'start','id':'fastdrag'},
                          {'type':'move','dx':30,'dy':20},
                          {'type':'drag','action':'end','id':'fastdrag'}]
try: protocol.motion('phone',struct.pack('<BBIhh',0xf1,1,12,20000,0))
except Invalid: pass
else: raise AssertionError('Out-of-range fast motion accepted')
assert not packet([13,'k','enter'])['ok']
print('PASS: negotiated binary motion, signed/absolute coordinates, replay rejection, loss-tolerant motion gaps, reliable drag ordering, and input bounds')
