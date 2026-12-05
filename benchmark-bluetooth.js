/* Simulated radio delays verify the cost reduction, not physical iPhone latency. */
const fs = require('node:fs');
global.window = {isSecureContext:true};
eval(fs.readFileSync(__dirname+'/ble-transport.js','utf8'));
const sleep = ms => new Promise(resolve=>setTimeout(resolve,ms));

async function run(fast) {
  const state={buffer:'',reply:{},writes:0,reads:0,motion:0,events:[]};
  const writer={async writeValueWithResponse(bytes) {
    state.writes++; await sleep(16);
    state.buffer+=new TextDecoder().decode(bytes);
    if(state.buffer.includes('\n')) {
      const packet=JSON.parse(state.buffer.trim()); state.buffer=''; state.events.push(packet.slice(1));
      state.reply={ok:true,seq:packet[0]};
      if(packet[1]==='a') Object.assign(state.reply,{chunk:180,fast_motion:!!fast});
    }
  }};
  const reader={async readValue() {state.reads++;await sleep(16); const bytes=new TextEncoder().encode(JSON.stringify(state.reply));return new DataView(bytes.buffer);}};
  const applyMotion=async bytes => {
    const frame=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    state.motion++; await sleep(fast==='request'?16:1);
    if(frame.byteLength>20 || frame.getUint8(0)!==0xf1) throw Error('Invalid fast frame');
    state.events.push(['m',frame.getInt16(6,true),frame.getInt16(8,true)]);
    state.reply={ok:true,seq:frame.getUint32(2,true)};
  };
  const motion=fast==='request' ? {properties:{writeWithoutResponse:false},writeValueWithResponse(frame){state.writes++;return applyMotion(frame);}}
    : {properties:{writeWithoutResponse:true},writeValueWithoutResponse:applyMotion};
  const device={name:'Test remote',addEventListener(){},gatt:{connected:true,
    async connect(){return this;},disconnect(){this.connected=false;},
    async getPrimaryService(){return {async getCharacteristic(uuid){
      if(uuid===window.PhoneBluetooth.input)return writer;
      if(uuid===window.PhoneBluetooth.motion)return motion;
      return reader;
    }};}}};
  Object.defineProperty(global,'navigator',{configurable:true,value:{bluetooth:{requestDevice:async()=>device}}});
  const client=new window.PhoneBluetooth(()=>{});
  await client.connect('test-token');
  const before={reads:state.reads,writes:state.writes};
  const start=performance.now();
  await Promise.all(Array.from({length:25},()=>client.send({type:'move',dx:123,dy:-45})));
  const elapsed=performance.now()-start;
  const result={mode:fast?('low-latency-'+fast):'compatibility',moves:25,milliseconds:Math.round(elapsed),
    motionWrites:state.motion,reliableWrites:state.writes-before.writes,statusReads:state.reads-before.reads};
  await client.send({type:'click',button:'left'});
  await client.send({type:'key',key:'enter'});
  if(JSON.stringify(state.events.slice(-2))!==JSON.stringify([['c','left'],['k','enter']])) throw Error('Reliable action ordering changed');
  if(fast && (result.statusReads!==0 || result.reliableWrites!==(fast==='request'?25:0) || result.motionWrites!==25)) throw Error('Fast motion still does extra GATT operations');
  if(!fast && (result.statusReads!==25 || result.reliableWrites!==25)) throw Error('Legacy acknowledgement path changed');
  return result;
}
(async()=>{
  const legacy=await run(false), fast=await run('command'), olderBrowser=await run('request');
  console.log(JSON.stringify({simulatedRadioDelay:true,legacy,fast,olderBrowser}));
  if(fast.milliseconds>=legacy.milliseconds*.8 || olderBrowser.milliseconds>=legacy.milliseconds*.8) throw Error('Fast-path pacing did not reduce delay');
  console.log('PASS: smaller single-write motion frames, no per-movement reads, legacy fallback, and ordered reliable actions.');
})().catch(error=>{console.error(error);process.exitCode=1;});
