class MonoPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Int16Array(1280);
    this.n = this.phase = this.sum = this.count = 0;
  }
  process(inputs) {
    const channel = inputs[0][0];
    if (!channel) return true;
    for (const sample of channel) {
      this.sum += sample;
      this.count++;
      this.phase += 16000;
      if (this.phase < sampleRate) continue;
      this.phase -= sampleRate;
      this.frame[this.n++] = Math.max(-32768, Math.min(32767, Math.round(32768 * this.sum / this.count)));
      this.sum = this.count = 0;
      if (this.n === this.frame.length) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
        this.frame = new Int16Array(1280);
        this.n = 0;
      }
    }
    return true;
  }
}
registerProcessor("voice-pcm", MonoPCM);
