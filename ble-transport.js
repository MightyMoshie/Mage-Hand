/* BLE packets are ordered, acknowledged, and encrypted by the paired link. */
(function () {
class PhoneBluetooth {
  static service = '19d10011-e8f2-537e-4f6c-d104768a1214';
  static input = '19d10002-e8f2-537e-4f6c-d104768a1214';
  static status = '19d10003-e8f2-537e-4f6c-d104768a1214';
  static motion = '19d10004-e8f2-537e-4f6c-d104768a1214';
  constructor(onDisconnect, onProgress = () => {}) {
    this.onDisconnect = onDisconnect;
    this.onProgress = onProgress;
    this.chain = Promise.resolve();
    this.chunk = 20;
    this.sequence = 0;
    this.fast = false;
    this.lastMotion = 0;
  }
  async waitFor(operation, message, milliseconds=15000) {
    let timer;
    try {
      return await Promise.race([operation,new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(new Error(message+' timed out. Check Bluetooth and any pairing prompt on the PC.')),milliseconds);
      })]);
    } finally { clearTimeout(timer); }
  }
  async connect(token) {
    if (!navigator.bluetooth) throw new Error('Open this HTTPS link in Bluefy on iPhone to use Bluetooth.');
    if (!window.isSecureContext) throw new Error('Bluetooth needs the private HTTPS remote link.');
    let stage = 'device selection';
    const progress = (name, message) => {
      stage = name;
      window.phoneRemoteDiagnostic?.('ble-stage', name);
      this.onProgress(message);
    };
    progress('device selection', 'Choose Mage Hand or your PC in the Bluetooth list…');
    this.device = await navigator.bluetooth.requestDevice({filters:[{services:[PhoneBluetooth.service]}]});
    const device = this.device;
    device.addEventListener('gattserverdisconnected', () => {
      if (this.device !== device) return;
      window.phoneRemoteDiagnostic?.('ble-disconnected', stage);
      this.onDisconnect();
    });
    try {
      progress('GATT connection', 'Connecting to '+(this.device.name || 'Phone Remote')+'…');
      const server = await this.waitFor(this.device.gatt.connect(),'Bluetooth connection');
      progress('service discovery', 'Finding the remote controls…');
      const service = await this.waitFor(server.getPrimaryService(PhoneBluetooth.service),'Bluetooth service discovery');
      this.writer = await this.waitFor(service.getCharacteristic(PhoneBluetooth.input),'Bluetooth input discovery');
      this.reader = await this.waitFor(service.getCharacteristic(PhoneBluetooth.status),'Bluetooth status discovery');
      this.sequence = 0; this.chunk = 20; this.chain = Promise.resolve();
      this.fast = false; this.lastMotion = 0;
      progress('encrypted authentication', 'Allow pairing on the phone and PC; checking access…');
      const info = await this.packet([0,'a',token]);
      if (info.fast_motion) {
        let motion;
        try { motion = await this.waitFor(service.getCharacteristic(PhoneBluetooth.motion),'Fast motion discovery',5000); }
        catch { /* Older/cached services keep the compatible acknowledged path. */ }
        const command = motion && typeof motion.writeValueWithoutResponse === 'function' && motion.properties?.writeWithoutResponse !== false;
        const request = motion && (typeof motion.writeValueWithResponse === 'function' || typeof motion.writeValue === 'function');
        if (command || request) {
          this.motionWriter = motion;
          this.motionWithoutResponse = command;
          await this.packet([++this.sequence,'f']);
          this.fast = true;
        }
      }
      if (!device.gatt.connected) throw new Error('Bluetooth disconnected during setup.');
      window.phoneRemoteDiagnostic?.('ble-mode', this.fast
        ? (this.motionWithoutResponse ? 'compact motion commands' : 'compact acknowledged motion')
        : 'compatibility');
      stage = 'ready';
      window.phoneRemoteDiagnostic?.('ble-stage', stage);
      return info;
    }
    catch (error) {
      window.phoneRemoteDiagnostic?.('ble-error', stage+': '+(error.message || 'Connection failed'));
      this.disconnect();
      throw new Error(stage+': '+(error.message || 'Bluetooth connection failed.'));
    }
  }
  async motionPacket(event) {
    if (!this.device?.gatt.connected) throw new Error('Bluetooth disconnected. Tap Connect Bluetooth to reconnect.');
    // One small command per animation frame avoids flooding Core Bluetooth.
    // The UI coalesces newer movement while this pacing promise is pending.
    const delay = Math.max(0,16-(performance.now()-this.lastMotion));
    if (delay) await new Promise(resolve=>setTimeout(resolve,delay));
    const frame = new DataView(new ArrayBuffer(event.type==='scroll'?8:10));
    frame.setUint8(0,0xf1);
    frame.setUint8(1,{move:1,position:2,scroll:3}[event.type]);
    frame.setUint32(2,++this.sequence,true);
    if (event.type==='position') {
      frame.setUint16(6,event.x,true); frame.setUint16(8,event.y,true);
    } else {
      frame.setInt16(6,event.type==='move'?event.dx:event.dy,true);
      if (event.type==='move') frame.setInt16(8,event.dy,true);
    }
    this.lastMotion = performance.now();
    const bytes = new Uint8Array(frame.buffer);
    const write = this.motionWithoutResponse ? this.motionWriter.writeValueWithoutResponse(bytes)
      : this.motionWriter.writeValueWithResponse ? this.motionWriter.writeValueWithResponse(bytes)
      : this.motionWriter.writeValue(bytes);
    await this.waitFor(write,'Bluetooth motion');
    return {ok:true};
  }
  async packet(packet) {
    if (!this.device?.gatt.connected) throw new Error('Bluetooth disconnected. Tap Connect Bluetooth to reconnect.');
    const bytes = new TextEncoder().encode(JSON.stringify(packet)+'\n');
    for (let offset=0; offset<bytes.length; offset+=this.chunk) {
      const data = bytes.slice(offset,offset+this.chunk);
      if (this.writer.writeValueWithResponse) await this.waitFor(this.writer.writeValueWithResponse(data),'Bluetooth write/pairing');
      else await this.waitFor(this.writer.writeValue(data),'Bluetooth write/pairing');
    }
    const value = await this.waitFor(this.reader.readValue(),'Bluetooth acknowledgement');
    const reply = JSON.parse(new TextDecoder().decode(value));
    if (!reply.ok || reply.seq !== packet[0]) throw new Error(reply.error || 'Bluetooth acknowledgement failed; reconnect.');
    if (reply.chunk) this.chunk = Math.max(20,Math.min(180,reply.chunk));
    return reply;
  }
  send(event) {
    const values = {
      move:()=>['m',event.dx,event.dy], position:()=>['p',event.x,event.y],
      scroll:()=>['s',event.dy], click:()=>['c',event.button], key:()=>['k',event.key],
      type:()=>['t',event.text], edit:()=>['e',event.remove,event.text],
      drag:()=>['d',event.action,event.id]
    };
    const work = this.chain.catch(()=>{}).then(() =>
      this.fast && ['move','position','scroll'].includes(event.type)
        ? this.motionPacket(event) : this.packet([++this.sequence,...values[event.type]() ]));
    this.chain = work;
    return work;
  }
  async finish() { await this.chain.catch(()=>{}); }
  disconnect() { if (this.device?.gatt) this.device.gatt.disconnect(); }
}
window.PhoneBluetooth = PhoneBluetooth;
})();
