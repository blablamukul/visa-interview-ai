"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { BROWSER_AUDIO_SAMPLE_RATE_HZ } from "@/lib/realtime-protocol";

export const AUDIO_WORKLET_MODULE_URL =
  "/worklets/visavoice-pcm16-processor.js?v=1";

interface WorkletAudioMessage {
  type: "audio";
  buffer: ArrayBuffer;
  level: number;
}

export interface AudioCaptureControls {
  error: string | null;
  isCapturing: boolean;
  isMuted: boolean;
  level: number;
  setMuted: (muted: boolean) => void;
  start: () => Promise<void>;
  stop: () => Promise<void>;
}

export function float32ToPcm16(
  samples: Float32Array,
): Int16Array<ArrayBuffer> {
  const pcm = new Int16Array(samples.length);
  for (let index = 0; index < samples.length; index += 1) {
    const sample = Math.max(-1, Math.min(1, samples[index]));
    pcm[index] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }
  return pcm;
}

function captureErrorMessage(error: unknown): string {
  if (error instanceof DOMException) {
    if (error.name === "NotAllowedError" || error.name === "SecurityError") {
      return "Microphone access is blocked. Allow access in your browser, then try again.";
    }
    if (error.name === "NotFoundError" || error.name === "DevicesNotFoundError") {
      return "No microphone was found. Connect one, then try again.";
    }
    if (error.name === "NotReadableError" || error.name === "TrackStartError") {
      return "Your microphone is in use by another application.";
    }
  }
  return error instanceof Error
    ? error.message
    : "The microphone could not be started.";
}

export function useAudioCapture(onPcm16: (buffer: ArrayBuffer) => void): AudioCaptureControls {
  const audioContextRef = useRef<AudioContext | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const sourceRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const workletRef = useRef<AudioWorkletNode | null>(null);
  const silentGainRef = useRef<GainNode | null>(null);
  const callbackRef = useRef(onPcm16);
  const mutedRef = useRef(false);
  const startingRef = useRef<Promise<void> | null>(null);
  const lifecycleRef = useRef(0);
  const mountedRef = useRef(true);
  const [isCapturing, setIsCapturing] = useState(false);
  const [isMuted, setIsMutedState] = useState(false);
  const [level, setLevel] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    callbackRef.current = onPcm16;
  }, [onPcm16]);

  const stop = useCallback(async () => {
    lifecycleRef.current += 1;
    const worklet = workletRef.current;
    if (worklet) {
      worklet.port.onmessage = null;
      worklet.disconnect();
      workletRef.current = null;
    }
    sourceRef.current?.disconnect();
    sourceRef.current = null;
    silentGainRef.current?.disconnect();
    silentGainRef.current = null;

    mediaStreamRef.current?.getTracks().forEach((track) => track.stop());
    mediaStreamRef.current = null;

    const context = audioContextRef.current;
    audioContextRef.current = null;
    if (context && context.state !== "closed") {
      await context.close().catch(() => undefined);
    }

    startingRef.current = null;
    if (mountedRef.current) {
      setIsCapturing(false);
      setLevel(0);
    }
  }, []);

  const start = useCallback(async () => {
    if (isCapturing || audioContextRef.current || mediaStreamRef.current) {
      return;
    }
    if (startingRef.current) {
      return startingRef.current;
    }

    const lifecycle = lifecycleRef.current + 1;
    lifecycleRef.current = lifecycle;
    const startPromise = (async () => {
      setError(null);
      if (
        typeof navigator === "undefined" ||
        !navigator.mediaDevices?.getUserMedia ||
        typeof AudioContext === "undefined" ||
        typeof AudioWorkletNode === "undefined"
      ) {
        throw new Error("This browser does not support the required microphone audio path.");
      }

      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          sampleRate: BROWSER_AUDIO_SAMPLE_RATE_HZ,
        },
      });
      if (lifecycle !== lifecycleRef.current || !mountedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      mediaStreamRef.current = stream;
      stream.getAudioTracks().forEach((track) => {
        track.enabled = !mutedRef.current;
      });

      const context = new AudioContext({
        latencyHint: "interactive",
        sampleRate: BROWSER_AUDIO_SAMPLE_RATE_HZ,
      });
      audioContextRef.current = context;
      await context.resume();

      await context.audioWorklet.addModule(AUDIO_WORKLET_MODULE_URL);
      if (lifecycle !== lifecycleRef.current || !mountedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        await context.close().catch(() => undefined);
        return;
      }

      const source = context.createMediaStreamSource(stream);
      const worklet = new AudioWorkletNode(context, "visavoice-pcm16", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [1],
      });
      const silentGain = context.createGain();
      silentGain.gain.value = 0;

      worklet.port.onmessage = (event: MessageEvent<WorkletAudioMessage>) => {
        const message = event.data;
        if (!message || message.type !== "audio" || !(message.buffer instanceof ArrayBuffer)) {
          return;
        }
        if (mutedRef.current) {
          if (mountedRef.current) {
            setLevel(0);
          }
          return;
        }
        if (mountedRef.current) {
          setLevel(Math.max(0, Math.min(1, message.level)));
        }
        callbackRef.current(message.buffer);
      };

      source.connect(worklet);
      worklet.connect(silentGain);
      silentGain.connect(context.destination);
      sourceRef.current = source;
      workletRef.current = worklet;
      silentGainRef.current = silentGain;
      if (mountedRef.current) {
        setIsCapturing(true);
      }
    })();

    startingRef.current = startPromise;
    try {
      await startPromise;
    } catch (startError) {
      await stop();
      const message = captureErrorMessage(startError);
      if (mountedRef.current) {
        setError(message);
      }
      throw new Error(message, { cause: startError });
    } finally {
      startingRef.current = null;
    }
  }, [isCapturing, stop]);

  const setMuted = useCallback((muted: boolean) => {
    mutedRef.current = muted;
    setIsMutedState(muted);
    mediaStreamRef.current?.getAudioTracks().forEach((track) => {
      track.enabled = !muted;
    });
    if (muted) {
      setLevel(0);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      void stop();
    };
  }, [stop]);

  return {
    error,
    isCapturing,
    isMuted,
    level,
    setMuted,
    start,
    stop,
  };
}
