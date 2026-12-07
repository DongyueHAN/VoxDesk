const assert = require('node:assert/strict');
const Resampler = require('../static/turn-resampler.js');

// Same continuous source split into device callbacks of different sizes.
for (const rate of [16000, 44100, 48000, 96000]) {
  const input = Float32Array.from({length: rate * 2 + 137}, (_, i) => Math.sin(i * .013) * .4);
  const run = (sizes) => {
    const frames = [];
    const resampler = new Resampler(rate, f => frames.push(f));
    for (let offset = 0, i = 0; offset < input.length; i++) {
      const end = Math.min(input.length, offset + sizes[i % sizes.length]);
      resampler.push(input.subarray(offset, end)); offset = end;
    }
    assert.equal(resampler.outputSamples, Math.floor(input.length * 16000 / rate));
    assert.equal(frames.length * 512 + resampler.used, resampler.outputSamples);
    return [...frames.flatMap(f => Array.from(f)), ...resampler.frame.subarray(0, resampler.used)];
  };
  const one = run([input.length]);
  assert.deepEqual(run([128]), one);
  assert.deepEqual(run([4096, 17, 128, 1, 511]), one);
  // Independent piecewise-constant integration reference, including boundaries.
  for (let k = 0; k < one.length; k++) {
    const a = k * rate / 16000, b = (k+1) * rate / 16000;
    let sum = 0;
    for (let i = Math.floor(a); i < Math.ceil(b); i++) sum += input[i] * Math.max(0, Math.min(b,i+1)-Math.max(a,i));
    const v = sum / (b-a);
    const expected = Math.trunc(v < 0 ? v*32768 : v*32767);
    assert.ok(Math.abs(one[k]-expected) <= 1);
  }
  console.log(`${rate} Hz: callback invariance, sample count, 512 framing, independent reference passed`);
}
