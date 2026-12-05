#!/usr/bin/python3
"""Encrypted BlueZ GATT transport for the existing authenticated input server."""
import argparse
import hmac
import http.client
import json
import signal
import struct
import time
from pathlib import Path

import dbus
import dbus.exceptions
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

# A distinct profile excludes cached entries from the retired Realtek setup.
SERVICE_UUID = "19d10011-e8f2-537e-4f6c-d104768a1214"
INPUT_UUID = "19d10002-e8f2-537e-4f6c-d104768a1214"
STATUS_UUID = "19d10003-e8f2-537e-4f6c-d104768a1214"
MOTION_UUID = "19d10004-e8f2-537e-4f6c-d104768a1214"
ROOT = "/org/phone_remote/ble"
PROP = "org.freedesktop.DBus.Properties"
GATT = "org.bluez.GattCharacteristic1"


class Rejected(dbus.exceptions.DBusException):
    _dbus_error_name = "org.bluez.Error.NotAuthorized"


class Invalid(dbus.exceptions.DBusException):
    _dbus_error_name = "org.bluez.Error.InvalidValueLength"


class LocalInput:
    def __init__(self):
        from server import TOKEN_FILE
        self.token = TOKEN_FILE.read_text().strip()

    def call(self, event=None):
        conn = http.client.HTTPConnection("127.0.0.1", 8765, timeout=4)
        try:
            conn.request("GET" if event is None else "POST", "/health" if event is None else "/event",
                         None if event is None else json.dumps(event),
                         {"X-Remote-Token":self.token, "Content-Type":"application/json"})
            response = conn.getresponse()
            data = json.loads(response.read())
            if response.status != 200:
                raise ValueError(data.get("error", "Input rejected"))
            return data
        finally:
            conn.close()


def decode_event(packet):
    code, values = packet[1], packet[2:]
    fields = {"m":("move",("dx","dy")), "p":("position",("x","y")),
              "s":("scroll",("dy",)), "c":("click",("button",)),
              "k":("key",("key",)), "t":("type",("text",)),
              "e":("edit",("remove","text")), "d":("drag",("action","id"))}
    if code not in fields:
        raise ValueError("Unknown input")
    kind, names = fields[code]
    if len(values) != len(names):
        raise ValueError("Invalid fields")
    event = dict(zip(names, values), type=kind)
    from server import validate_event
    validate_event(event)
    return event


class Protocol:
    def __init__(self, local, allow_fast=False, audit=lambda message: None):
        self.local = local
        self.allow_fast = allow_fast
        self.audit = audit
        self.clients = {}

    def client(self, device):
        if not device:
            raise Rejected("A Bluetooth device is required")
        return self.clients.setdefault(device, {"buffer":bytearray(), "auth":False,
            "seq":-1, "reply":{"ok":False,"error":"Authenticate first"},
            "chunk":20, "updated":time.monotonic(), "drag":None, "fast":False})

    def write(self, device, data, mtu=23):
        client = self.client(device)
        if time.monotonic()-client["updated"] > 5:
            client["buffer"].clear()
        client["updated"] = time.monotonic()
        client["chunk"] = max(20, min(180, int(mtu)-3))
        if len(data) > 512 or len(client["buffer"])+len(data) > 8192:
            client["buffer"].clear()
            raise Invalid("Input frame too large")
        client["buffer"].extend(data)
        while b"\n" in client["buffer"]:
            line, _, remaining = client["buffer"].partition(b"\n")
            client["buffer"] = bytearray(remaining)
            self.frame(client, line)

    def frame(self, client, line):
        seq = None
        try:
            packet = json.loads(line)
            if not isinstance(packet, list) or len(packet)<2 or type(packet[0]) is not int or not 0<=packet[0]<2**31:
                raise ValueError("Invalid packet")
            seq, code = packet[:2]
            if code == "a":
                if len(packet)!=3 or not isinstance(packet[2],str) or not hmac.compare_digest(packet[2], self.local.token):
                    raise Rejected("Invalid access token")
                if client["drag"]:
                    self.local.call({"type":"drag","action":"end","id":client["drag"]})
                info = self.local.call()
                client.update(auth=True,seq=seq,drag=None,fast=False)
                client["reply"] = dict(info, seq=seq, chunk=client["chunk"], transport="bluetooth", fast_motion=self.allow_fast)
                self.audit("Bluetooth token authentication accepted")
                return
            if not client["auth"]:
                raise Rejected("Authenticate first")
            if seq == client["seq"]:
                return  # Re-reading/retrying an acknowledged frame never repeats input.
            if seq < client["seq"] or (not client["fast"] and seq != client["seq"]+1):
                raise ValueError("Input sequence mismatch; reconnect")
            if code == "f":
                if not self.allow_fast: raise ValueError("Experimental fast mode is disabled")
                if len(packet)!=2: raise ValueError("Invalid fast-mode request")
                client["fast"] = True
                client["seq"] = seq
                client["reply"] = {"ok":True,"seq":seq,"fast_motion":True}
                return
            event = decode_event(packet)
            self.local.call(event)
            if event["type"] == "drag":
                if event["action"] == "start": client["drag"] = event["id"]
                elif event["action"] == "end" and client["drag"] == event["id"]: client["drag"] = None
            client["seq"] = seq
            client["reply"] = {"ok":True,"seq":seq}
        except Exception as exc:
            # A failed frame invalidates this connection's authorization. No
            # input is retried automatically after an ambiguous failure.
            client["auth"] = False
            client["reply"] = {"ok":False,"seq":seq,"error":"Access denied" if isinstance(exc,Rejected) else "Input rejected; reconnect"}
            self.audit("Bluetooth frame rejected: "+type(exc).__name__)

    def motion(self, device, data):
        client = self.client(device)
        if not client["auth"] or not client["fast"]:
            raise Rejected("Authenticate and enable fast motion first")
        try:
            if len(data) not in (8,10) or data[0] != 0xF1:
                raise ValueError("Invalid motion frame")
            kind, seq = data[1], struct.unpack_from("<I",data,2)[0]
            if seq >= 2**31: raise ValueError("Invalid sequence")
            if seq <= client["seq"]: return  # Ignore stale/duplicate motion, never replay it.
            if kind==1 and len(data)==10:
                x,y=struct.unpack_from("<hh",data,6)
                event={"type":"move","dx":x,"dy":y}
            elif kind==2 and len(data)==10:
                x,y=struct.unpack_from("<HH",data,6)
                event={"type":"position","x":x,"y":y}
            elif kind==3 and len(data)==8:
                event={"type":"scroll","dy":struct.unpack_from("<h",data,6)[0]}
            else: raise ValueError("Unknown motion")
            from server import validate_event
            validate_event(event)
            self.local.call(event)
            client["seq"] = seq
            client["reply"] = {"ok":True,"seq":seq}
        except Exception:
            client["auth"] = False
            client["reply"] = {"ok":False,"seq":None,"error":"Motion rejected; reconnect"}
            raise Invalid("Invalid motion frame")

    def read(self, device):
        return json.dumps(self.client(device)["reply"],separators=(",",":")).encode()

    def disconnect(self, device):
        client = self.clients.pop(device, None)
        if client and client["drag"]:
            try: self.local.call({"type":"drag","action":"end","id":client["drag"]})
            except Exception: pass  # The shared three-second drag lease also releases it.


class PropertyObject(dbus.service.Object):
    @dbus.service.method(PROP, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        return self.properties().get(str(interface), {})

    @dbus.service.method(PROP, in_signature="ss", out_signature="v")
    def Get(self, interface, name):
        return self.properties()[str(interface)][str(name)]


class Service(PropertyObject):
    def __init__(self, bus):
        self.path = ROOT+"/service0"
        super().__init__(bus,self.path)

    def properties(self):
        return {"org.bluez.GattService1":{"UUID":SERVICE_UUID,"Primary":dbus.Boolean(True)}}


class Characteristic(PropertyObject):
    def __init__(self,bus,service,protocol,kind):
        self.path, self.service, self.protocol, self.kind = service.path+"/"+kind, service, protocol, kind
        super().__init__(bus,self.path)

    def properties(self):
        flags = {"input":["write","encrypt-write"], "motion":["write","write-without-response","encrypt-write"],
                 "status":["read","encrypt-read"]}[self.kind]
        return {GATT:{"UUID":{"input":INPUT_UUID,"motion":MOTION_UUID,"status":STATUS_UUID}[self.kind],
                      "Service":dbus.ObjectPath(self.service.path),"Flags":dbus.Array(flags,signature="s")}}

    @dbus.service.method(GATT,in_signature="aya{sv}",out_signature="")
    def WriteValue(self,value,options):
        if self.kind=="status": raise Rejected("Read-only")
        if int(options.get("offset",0)): raise Invalid("Use chunked frames")
        if self.kind=="motion":
            self.protocol.motion(str(options.get("device","")),bytes(value))
        else:
            self.protocol.write(str(options.get("device","")),bytes(value),options.get("mtu",23))

    @dbus.service.method(GATT,in_signature="a{sv}",out_signature="ay")
    def ReadValue(self,options):
        if self.kind!="status": raise Rejected("Write-only")
        data=self.protocol.read(str(options.get("device","")))
        return dbus.Array(data[int(options.get("offset",0)):],signature="y")


class Application(dbus.service.Object):
    def __init__(self,bus,protocol):
        super().__init__(bus,ROOT)
        service=Service(bus)
        self.objects=[service,Characteristic(bus,service,protocol,"input"),Characteristic(bus,service,protocol,"status"),
                      Characteristic(bus,service,protocol,"motion")]

    @dbus.service.method("org.freedesktop.DBus.ObjectManager",out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        return {obj.path:obj.properties() for obj in self.objects}


class Advertisement(PropertyObject):
    def __init__(self,bus,name="Phone Remote"):
        self.name=name
        self.path=ROOT+"/advertisement"
        super().__init__(bus,self.path)

    def properties(self):
        return {"org.bluez.LEAdvertisement1":{"Type":"peripheral","Discoverable":dbus.Boolean(True),
                "ServiceUUIDs":dbus.Array([SERVICE_UUID],signature="s"),"LocalName":self.name}}

    @dbus.service.method("org.bluez.LEAdvertisement1",in_signature="",out_signature="")
    def Release(self):
        print("Bluetooth advertisement released",flush=True)


def resolve_adapter(objects, selector):
    for path, interfaces in objects.items():
        props = interfaces.get("org.bluez.Adapter1", {})
        if props and (str(path) == "/org/bluez/"+selector or
                      str(props.get("Address", "")).upper() == selector.upper()):
            return str(path), str(props.get("Address", "unknown"))
    raise ValueError("Configured Bluetooth adapter was not found: "+selector)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--adapter",default="hci0",help="Controller MAC address or hci name")
    parser.add_argument("--name",default="Phone Remote",help="Bluetooth discovery name")
    parser.add_argument("--fast-motion",action="store_true",help="Enable experimental binary motion transport")
    args=parser.parse_args()
    DBusGMainLoop(set_as_default=True)
    bus=dbus.SystemBus()
    local=LocalInput()
    for attempt in range(40):
        try: local.call(); break
        except (OSError, http.client.HTTPException):
            if attempt==39: raise
            time.sleep(.3)
    protocol=Protocol(local,allow_fast=args.fast_motion,audit=lambda message:print(message,flush=True))
    app=Application(bus,protocol); advertisement=Advertisement(bus,args.name)
    manager=dbus.Interface(bus.get_object("org.bluez","/"),"org.freedesktop.DBus.ObjectManager")
    adapter_path, adapter_address=resolve_adapter(manager.GetManagedObjects(), args.adapter)
    adapter=bus.get_object("org.bluez",adapter_path)
    gatt=dbus.Interface(adapter,"org.bluez.GattManager1")
    advertising=dbus.Interface(adapter,"org.bluez.LEAdvertisingManager1")
    loop=GLib.MainLoop()
    errors=[]

    def failed(error):
        errors.append(error); print("Bluetooth setup failed:",error,flush=True); loop.quit()

    def registered():
        advertising.RegisterAdvertisement(advertisement.path,{},reply_handler=lambda:print(
            "Bluetooth ready: "+args.name+" on "+adapter_path.rsplit("/",1)[-1]+" ("+adapter_address+") · "+
            ("experimental fast motion" if args.fast_motion else "compatibility"),flush=True),error_handler=failed)

    def changed(interface,values,invalid,path=None):
        if str(interface)=="org.bluez.Device1" and str(path).startswith(adapter_path+"/"):
            state={name:bool(values[name]) for name in ("Connected","Paired","ServicesResolved") if name in values}
            if state: print("Bluetooth peer state:",json.dumps(state),flush=True)
        if str(interface)=="org.bluez.Device1" and "Connected" in values and not values["Connected"]:
            protocol.disconnect(str(path))

    bus.add_signal_receiver(changed,dbus_interface=PROP,signal_name="PropertiesChanged",path_keyword="path")
    gatt.RegisterApplication(ROOT,{},reply_handler=registered,error_handler=failed)
    for signum in (signal.SIGTERM,signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT,signum,lambda:loop.quit() or False)
    try: loop.run()
    finally:
        for device in list(protocol.clients): protocol.disconnect(device)
        try: advertising.UnregisterAdvertisement(advertisement.path)
        except dbus.DBusException: pass
        try: gatt.UnregisterApplication(ROOT)
        except dbus.DBusException: pass
    if errors: raise SystemExit(1)


if __name__=="__main__": main()
