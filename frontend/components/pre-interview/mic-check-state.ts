const AUDIBLE_RMS_THRESHOLD = 0.018;

export const REQUIRED_AUDIBLE_FRAMES = 3;

export function microphoneFrameRms(samples: Uint8Array): number {
  if (samples.length === 0) return 0;
  let squaredTotal = 0;
  for (const sample of samples) {
    const normalized = (sample - 128) / 128;
    squaredTotal += normalized * normalized;
  }
  return Math.sqrt(squaredTotal / samples.length);
}

export function isAudibleMicrophoneFrame(samples: Uint8Array): boolean {
  return microphoneFrameRms(samples) >= AUDIBLE_RMS_THRESHOLD;
}

export function hasNonSilentCapture(
  recordingBytes: number,
  audibleFrames: number,
): boolean {
  return recordingBytes > 0 && audibleFrames >= REQUIRED_AUDIBLE_FRAMES;
}
