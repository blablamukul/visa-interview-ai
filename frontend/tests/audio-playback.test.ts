import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react", () => ({
  useCallback: (callback: unknown) => callback,
  useEffect: () => undefined,
  useRef: (initialValue: unknown) => ({ current: initialValue }),
  useState: (initialValue: unknown) => [initialValue, vi.fn()],
}));

import {
  BARGE_IN_FADE_SECONDS,
  useAudioPlayback,
} from "@/hooks/useAudioPlayback";

class FakeAudioParam {
  value = 1;
  readonly ramps: Array<{ value: number; endTime: number }> = [];

  cancelScheduledValues(): void {}

  setValueAtTime(value: number): void {
    this.value = value;
  }

  linearRampToValueAtTime(value: number, endTime: number): void {
    this.value = value;
    this.ramps.push({ value, endTime });
  }
}

class FakeGainNode {
  readonly gain = new FakeAudioParam();

  connect(): void {}

  disconnect(): void {}
}

class FakeAudioBufferSourceNode {
  buffer: AudioBuffer | null = null;
  onended: (() => void) | null = null;
  readonly stop = vi.fn();

  connect(): void {}

  disconnect(): void {}

  start(): void {}
}

class FakeAudioContext {
  static instances: FakeAudioContext[] = [];

  readonly currentTime = 1;
  readonly destination = {} as AudioDestinationNode;
  readonly gain = new FakeGainNode();
  readonly sources: FakeAudioBufferSourceNode[] = [];
  state: AudioContextState = "running";

  constructor() {
    FakeAudioContext.instances.push(this);
  }

  createBuffer(_channels: number, length: number, sampleRate: number): AudioBuffer {
    return {
      copyToChannel: vi.fn(),
      duration: length / sampleRate,
    } as unknown as AudioBuffer;
  }

  createBufferSource(): AudioBufferSourceNode {
    const source = new FakeAudioBufferSourceNode();
    this.sources.push(source);
    return source as unknown as AudioBufferSourceNode;
  }

  createGain(): GainNode {
    return this.gain as unknown as GainNode;
  }

  close(): Promise<void> {
    this.state = "closed";
    return Promise.resolve();
  }

  resume(): Promise<void> {
    this.state = "running";
    return Promise.resolve();
  }
}

function officerAudio(): ArrayBuffer {
  return new Int16Array([4_096, -4_096, 4_096, -4_096]).buffer;
}

describe("officer audio playback clearing", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    FakeAudioContext.instances = [];
    vi.stubGlobal("window", globalThis);
    vi.stubGlobal("AudioContext", FakeAudioContext);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("coalesces the assistant_audio_clear and barge_in pair into one fade", async () => {
    const playback = useAudioPlayback();
    await playback.prepare();
    playback.play(officerAudio());

    const context = FakeAudioContext.instances[0];
    const source = context.sources[0];

    playback.clear();
    playback.clear();

    expect(source.stop).not.toHaveBeenCalled();
    expect(context.gain.gain.ramps.filter((ramp) => ramp.value === 0)).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(BARGE_IN_FADE_SECONDS * 1_000 + 16);

    expect(source.stop).toHaveBeenCalledTimes(1);
    expect(context.gain.gain.ramps.filter((ramp) => ramp.value === 1)).toHaveLength(1);
  });

  it("adds newly queued audio to an in-flight clear without orphaning the first source", async () => {
    const playback = useAudioPlayback();
    await playback.prepare();
    playback.play(officerAudio());
    const context = FakeAudioContext.instances[0];
    const firstSource = context.sources[0];

    playback.clear();
    playback.play(officerAudio());
    const secondSource = context.sources[1];
    playback.clear();

    await vi.advanceTimersByTimeAsync(BARGE_IN_FADE_SECONDS * 1_000 + 16);

    expect(firstSource.stop).toHaveBeenCalledTimes(1);
    expect(secondSource.stop).toHaveBeenCalledTimes(1);
    expect(context.gain.gain.ramps.filter((ramp) => ramp.value === 0)).toHaveLength(1);
  });
});
