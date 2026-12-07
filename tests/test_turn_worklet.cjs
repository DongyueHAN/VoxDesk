const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const messages = [];
const sandbox = {
  sampleRate: 48000, currentTime: 75, Float32Array, Int16Array,
  AudioWorkletProcessor: class { constructor() { this.port = { postMessage: item => messages.push(item) }; } },
  registerProcessor: (name, cls) => { sandbox.Processor = cls; },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/turn-resampler.js'),'utf8'),sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../static/turn-worklet.js'),'utf8').replace(/^import .*;\s*/m,''),sandbox);
const processor = new sandbox.Processor();
processor.process([[]]); // Disconnected AudioContext time is unrelated to capture.
sandbox.currentTime = 100;
for (let block=0; block<36; block++) {
  sandbox.currentTime = 100+block*128/48000;
  processor.process([[new Float32Array(128).fill(.5),new Float32Array(128).fill(-.25)]]);
}
assert.equal(messages.length,3);
for (let i=0; i<3; i++) {
  assert.equal(messages[i].pcm.byteLength,1024);
  assert.ok(Math.abs(messages[i].endContextTime-(100+(i+1)*.032))<1e-10);
  assert.ok([...new Int16Array(messages[i].pcm)].every(v=>v===4095));
}
console.log('Worklet capture origin, frame timestamps, stereo mixing and PCM framing passed');
