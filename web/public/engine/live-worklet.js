// Runs on the audio render thread. Just hands raw mic samples to the main
// thread continuously -- resampling/encoding happens there, where it's
// easier to debug. Gemini Live needs a continuous stream (including
// silence) for its own server-side VAD to detect turn boundaries, so this
// never stops posting chunks while the mic is open.
class CaptureProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const input = inputs[0];
    if (input && input[0] && input[0].length > 0) {
      this.port.postMessage(input[0].slice());
    }
    return true;
  }
}
registerProcessor("capture-processor", CaptureProcessor);
