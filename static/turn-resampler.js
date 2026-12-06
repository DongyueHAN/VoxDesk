/* Continuous area resampling. Integer rate units preserve phase across callbacks. */
class TurnResampler {
  constructor(sourceRate, emit) {
    this.rate = sourceRate;
    this.emit = emit;
    this.weight = 0;
    this.sum = 0;
    this.frame = new Int16Array(512);
    this.used = 0;
    this.inputSamples = 0;
    this.outputSamples = 0;
  }
  push(input) {
    for (const value of input) {
      this.inputSamples++;
      let remaining = 16000;
      while (remaining > 0) {
        const take = Math.min(remaining, this.rate - this.weight);
        this.sum += value * take;
        this.weight += take;
        remaining -= take;
        if (this.weight === this.rate) {
          const v = Math.max(-1, Math.min(1, this.sum / this.rate));
          this.frame[this.used++] = v < 0 ? v * 32768 : v * 32767;
          this.outputSamples++;
          this.weight = this.sum = 0;
          if (this.used === 512) {
            const frame = this.frame;
            this.frame = new Int16Array(512);
            this.used = 0;
            this.emit(frame);
          }
        }
      }
    }
  }
}
globalThis.TurnResampler = TurnResampler;
if (typeof module !== "undefined") module.exports = TurnResampler;
