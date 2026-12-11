"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { OFFICER_AUDIO_SAMPLE_RATE_HZ } from "@/lib/realtime-protocol";

export const BARGE_IN_FADE_SECONDS = 0.035;

export interface AudioPlaybackControls {
  clear: () => void;
  close: () => Promise<void>;
  isPlaying: boolean;
  level: number;
  play: (pcm16: ArrayBuffer) => void;
  prepare: () => Promise<void>;
  runAfterDrain: (callback: () => void) => void;
}

export function pcm16ToFloat32(
  pcm16: Int16Array,
): Float32Array<ArrayBuffer> {
  const samples = new Float32Array(pcm16.length);
  for (let index = 0; index < pcm16.length; index += 1) {
    samples[index] = pcm16[index] / 0x8000;
  }
  return samples;
}

export function pcm16RootMeanSquare(pcm16: Int16Array): number {
  if (pcm16.length === 0) {
    return 0;
  }
  let squareSum = 0;
  for (let index = 0; index < pcm16.length; index += 1) {
    const sample = pcm16[index] / 0x8000;
    squareSum += sample * sample;
  }
  return Math.sqrt(squareSum / pcm16.length);
}

export function useAudioPlayback(): AudioPlaybackControls {
  const audioContextRef = useRef<AudioContext | null>(null);
  const gainRef = useRef<GainNode | null>(null);
  const nextStartTimeRef = useRef(0);
  const sourcesRef = useRef(new Set<AudioBufferSourceNode>());
  const fadingSourcesRef = useRef(new Set<AudioBufferSourceNode>());
  const fadeTimerRef = useRef<number | null>(null);
  const drainTimerRef = useRef<number | null>(null);
  const levelTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const [isPlaying, setIsPlaying] = useState(false);
  const [level, setLevel] = useState(0);

  const getContext = useCallback(() => {
    if (typeof AudioContext === "undefined") {
      throw new Error("This browser does not support interview audio playback.");
    }
    if (!audioContextRef.current || audioContextRef.current.state === "closed") {
      const context = new AudioContext({
        latencyHint: "interactive",
        sampleRate: OFFICER_AUDIO_SAMPLE_RATE_HZ,
      });
      const gain = context.createGain();
      gain.connect(context.destination);
      audioContextRef.current = context;
      gainRef.current = gain;
      nextStartTimeRef.current = context.currentTime;
    }
    return audioContextRef.current;
  }, []);

  const prepare = useCallback(async () => {
    const context = getContext();
    if (context.state === "suspended") {
      await context.resume();
    }
  }, [getContext]);

  const scheduleIdleState = useCallback((context: AudioContext) => {
    if (levelTimerRef.current !== null) {
      window.clearTimeout(levelTimerRef.current);
    }
    const remainingMs = Math.max(0, nextStartTimeRef.current - context.currentTime) * 1_000;
    levelTimerRef.current = window.setTimeout(() => {
      levelTimerRef.current = null;
      if (mountedRef.current) {
        setIsPlaying(false);
        setLevel(0);
      }
    }, remainingMs + 25);
  }, []);

  const play = useCallback(
    (pcmBuffer: ArrayBuffer) => {
      if (pcmBuffer.byteLength < 2) {
        return;
      }
      const context = getContext();
      if (context.state === "suspended") {
        void context.resume();
      }

      const pcm16 = new Int16Array(pcmBuffer);
      const float32 = pcm16ToFloat32(pcm16);
      const audioBuffer = context.createBuffer(
        1,
        float32.length,
        OFFICER_AUDIO_SAMPLE_RATE_HZ,
      );
      audioBuffer.copyToChannel(float32, 0);

      const source = context.createBufferSource();
      source.buffer = audioBuffer;
      source.connect(gainRef.current ?? context.destination);
      const startTime = Math.max(context.currentTime, nextStartTimeRef.current);
      source.start(startTime);
      nextStartTimeRef.current = startTime + audioBuffer.duration;
      sourcesRef.current.add(source);
      source.onended = () => {
        sourcesRef.current.delete(source);
        source.disconnect();
      };

      if (mountedRef.current) {
        setIsPlaying(true);
        setLevel(Math.max(0, Math.min(1, pcm16RootMeanSquare(pcm16))));
      }
      scheduleIdleState(context);
    },
    [getContext, scheduleIdleState],
  );

  const clearNonFadeTimers = useCallback(() => {
    if (drainTimerRef.current !== null) {
      window.clearTimeout(drainTimerRef.current);
      drainTimerRef.current = null;
    }
    if (levelTimerRef.current !== null) {
      window.clearTimeout(levelTimerRef.current);
      levelTimerRef.current = null;
    }
  }, []);

  const clearTimers = useCallback(() => {
    if (fadeTimerRef.current !== null) {
      window.clearTimeout(fadeTimerRef.current);
      fadeTimerRef.current = null;
    }
    clearNonFadeTimers();
  }, [clearNonFadeTimers]);

  const clear = useCallback(() => {
    const context = audioContextRef.current;
    const gain = gainRef.current;
    for (const source of sourcesRef.current) {
      fadingSourcesRef.current.add(source);
    }
    sourcesRef.current.clear();
    nextStartTimeRef.current = context?.currentTime ?? 0;
    clearNonFadeTimers();
    setIsPlaying(false);
    setLevel(0);

    if (!context || context.state === "closed" || !gain) {
      if (fadeTimerRef.current !== null) {
        window.clearTimeout(fadeTimerRef.current);
        fadeTimerRef.current = null;
      }
      for (const source of fadingSourcesRef.current) {
        try {
          source.stop();
        } catch {
          // The source may already have ended.
        }
      }
      fadingSourcesRef.current.clear();
      return;
    }

    // assistant_audio_clear and barge_in are consecutive server frames for one
    // interruption. Keep the first fade alive when the second clear arrives,
    // and fold in any audio that was queued between the two frames.
    if (fadeTimerRef.current !== null) {
      return;
    }

    if (fadingSourcesRef.current.size === 0) {
      const now = context.currentTime;
      gain.gain.cancelScheduledValues(now);
      gain.gain.setValueAtTime(1, now);
      return;
    }

    const now = context.currentTime;
    gain.gain.cancelScheduledValues(now);
    gain.gain.setValueAtTime(gain.gain.value, now);
    gain.gain.linearRampToValueAtTime(0, now + BARGE_IN_FADE_SECONDS);

    fadeTimerRef.current = window.setTimeout(() => {
      fadeTimerRef.current = null;
      for (const source of fadingSourcesRef.current) {
        try {
          source.stop();
        } catch {
          // The source may already have ended.
        }
      }
      fadingSourcesRef.current.clear();
      const resetAt = context.currentTime;
      gain.gain.cancelScheduledValues(resetAt);
      gain.gain.setValueAtTime(0, resetAt);
      gain.gain.linearRampToValueAtTime(1, resetAt + BARGE_IN_FADE_SECONDS);
    }, BARGE_IN_FADE_SECONDS * 1_000 + 15);
  }, [clearNonFadeTimers]);

  const runAfterDrain = useCallback((callback: () => void) => {
    const context = audioContextRef.current;
    if (!context || context.state === "closed") {
      callback();
      return;
    }
    const remainingMs = Math.max(0, nextStartTimeRef.current - context.currentTime) * 1_000;
    if (remainingMs <= 10) {
      callback();
      return;
    }
    if (drainTimerRef.current !== null) {
      window.clearTimeout(drainTimerRef.current);
    }
    drainTimerRef.current = window.setTimeout(() => {
      drainTimerRef.current = null;
      callback();
    }, remainingMs + 50);
  }, []);

  const close = useCallback(async () => {
    clearTimers();
    const sourcesToClose = new Set([
      ...sourcesRef.current,
      ...fadingSourcesRef.current,
    ]);
    for (const source of sourcesToClose) {
      try {
        source.stop();
      } catch {
        // The source may already have ended.
      }
      source.disconnect();
    }
    sourcesRef.current.clear();
    fadingSourcesRef.current.clear();
    nextStartTimeRef.current = 0;
    gainRef.current?.disconnect();
    gainRef.current = null;
    const context = audioContextRef.current;
    audioContextRef.current = null;
    if (context && context.state !== "closed") {
      await context.close().catch(() => undefined);
    }
    if (mountedRef.current) {
      setIsPlaying(false);
      setLevel(0);
    }
  }, [clearTimers]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      void close();
    };
  }, [close]);

  return {
    clear,
    close,
    isPlaying,
    level,
    play,
    prepare,
    runAfterDrain,
  };
}
