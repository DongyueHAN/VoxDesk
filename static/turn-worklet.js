import "/turn-resampler.js";

class TurnCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.inputStartTime = null;
    this.resampler = new globalThis.TurnResampler(sampleRate, (frame) => {
      const endContextTime = this.inputStartTime + this.resampler.outputSamples / 16000;
      this.port.postMessage({ pcm: frame.buffer, endContextTime }, [frame.buffer]);
    });
  }
  process(inputs) {
    const channels = inputs[0];
    if (channels && channels.length) {
      if (this.inputStartTime === null) this.inputStartTime = currentTime;
      // getUserMedia requests mono; average if a device still provides stereo.
      if (channels.length === 1) this.resampler.push(channels[0]);
      else {
        const mono = new Float32Array(channels[0].length);
        for (const channel of channels) {
          for (let i = 0; i < mono.length; i++) mono[i] += channel[i] / channels.length;
        }
        this.resampler.push(mono);
      }
    }
    return true;
  }
}
registerProcessor("turn-capture", TurnCaptureProcessor);
