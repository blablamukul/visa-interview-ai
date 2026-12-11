const BUFFER_SIZE = 2_048;

class VisaVoicePcm16Processor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Int16Array(BUFFER_SIZE);
    this.writeIndex = 0;
    this.squareSum = 0;
  }

  flush() {
    if (this.writeIndex === 0) {
      return;
    }
    const chunk = this.buffer.slice(0, this.writeIndex);
    const level = Math.sqrt(this.squareSum / this.writeIndex);
    this.port.postMessage(
      { type: "audio", buffer: chunk.buffer, level },
      [chunk.buffer],
    );
    this.writeIndex = 0;
    this.squareSum = 0;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) {
      return true;
    }
    const samples = input[0];
    for (let index = 0; index < samples.length; index += 1) {
      const sample = Math.max(-1, Math.min(1, samples[index]));
      this.squareSum += sample * sample;
      this.buffer[this.writeIndex] =
        sample < 0 ? sample * 0x8000 : sample * 0x7fff;
      this.writeIndex += 1;
      if (this.writeIndex >= this.buffer.length) {
        this.flush();
      }
    }
    return true;
  }
}

registerProcessor("visavoice-pcm16", VisaVoicePcm16Processor);
