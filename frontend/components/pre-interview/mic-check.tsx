"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, Check, Mic, Play, RotateCcw, Square } from "lucide-react";

import {
  hasNonSilentCapture,
  isAudibleMicrophoneFrame,
} from "./mic-check-state";

type MicStatus =
  | "idle"
  | "requesting"
  | "recording"
  | "recorded"
  | "ready"
  | "error";

interface MicCheckProps {
  onReadyChange: (ready: boolean) => void;
}

function recorderOptions(): MediaRecorderOptions | undefined {
  if (typeof MediaRecorder === "undefined") return undefined;
  for (const mimeType of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"]) {
    if (MediaRecorder.isTypeSupported(mimeType)) return { mimeType };
  }
  return undefined;
}

export function MicCheck({ onReadyChange }: MicCheckProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const animationRef = useRef<number | null>(null);
  const countdownRef = useRef<number | null>(null);
  const stopTimerRef = useRef<number | null>(null);
  const audioUrlRef = useRef<string | null>(null);
  const audibleFramesRef = useRef(0);
  const playbackEligibleRef = useRef(false);
  const recordingActiveRef = useRef(false);
  const recordingFailedRef = useRef(false);
  const [status, setStatus] = useState<MicStatus>("idle");
  const [secondsLeft, setSecondsLeft] = useState(3);
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const stopLiveInput = useCallback(() => {
    recordingActiveRef.current = false;
    if (animationRef.current !== null) {
      window.cancelAnimationFrame(animationRef.current);
      animationRef.current = null;
    }
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    const context = audioContextRef.current;
    audioContextRef.current = null;
    if (context && context.state !== "closed") void context.close();
  }, []);

  const clearTimers = useCallback(() => {
    if (countdownRef.current !== null) {
      window.clearInterval(countdownRef.current);
      countdownRef.current = null;
    }
    if (stopTimerRef.current !== null) {
      window.clearTimeout(stopTimerRef.current);
      stopTimerRef.current = null;
    }
  }, []);

  const drawWaveform = useCallback((analyser: AnalyserNode) => {
    const samples = new Uint8Array(analyser.fftSize);
    analyser.getByteTimeDomainData(samples);
    if (
      recordingActiveRef.current &&
      isAudibleMicrophoneFrame(samples)
    ) {
      audibleFramesRef.current += 1;
    }

    const canvas = canvasRef.current;
    if (!canvas) {
      animationRef.current = window.requestAnimationFrame(() => drawWaveform(analyser));
      return;
    }
    const context = canvas.getContext("2d");
    if (!context) {
      animationRef.current = window.requestAnimationFrame(() => drawWaveform(analyser));
      return;
    }
    const scale = window.devicePixelRatio || 1;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
    }
    context.setTransform(scale, 0, 0, scale, 0, 0);
    context.clearRect(0, 0, width, height);
    const bars = 32;
    const gap = 3;
    const barWidth = Math.max(2, (width - gap * (bars - 1)) / bars);
    const sampleSize = Math.max(1, Math.floor(samples.length / bars));
    for (let index = 0; index < bars; index += 1) {
      let peak = 0;
      for (let sampleIndex = 0; sampleIndex < sampleSize; sampleIndex += 1) {
        const value = Math.abs(samples[index * sampleSize + sampleIndex] - 128) / 128;
        peak = Math.max(peak, value);
      }
      const barHeight = Math.max(3, Math.min(height - 6, peak * height * 2.8));
      context.fillStyle = peak > 0.035 ? "#25459A" : "#E3DDCF";
      context.beginPath();
      context.roundRect(
        index * (barWidth + gap),
        (height - barHeight) / 2,
        barWidth,
        barHeight,
        Math.min(barWidth / 2, 3),
      );
      context.fill();
    }
    animationRef.current = window.requestAnimationFrame(() => drawWaveform(analyser));
  }, []);

  const runCheck = useCallback(async () => {
    clearTimers();
    stopLiveInput();
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
    playbackEligibleRef.current = false;
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.removeAttribute("src");
      audioRef.current.load();
    }
    onReadyChange(false);
    audibleFramesRef.current = 0;
    recordingFailedRef.current = false;
    setPlaying(false);
    setError(null);
    setSecondsLeft(3);
    setStatus("requesting");
    try {
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
        throw new Error("This browser does not support the microphone check.");
      }
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          autoGainControl: true,
          echoCancellation: true,
          noiseSuppression: true,
        },
      });
      streamRef.current = stream;
      const AudioContextClass = window.AudioContext;
      const audioContext = new AudioContextClass();
      audioContextRef.current = audioContext;
      const source = audioContext.createMediaStreamSource(stream);
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.72;
      source.connect(analyser);
      drawWaveform(analyser);

      const chunks: Blob[] = [];
      const recorder = new MediaRecorder(stream, recorderOptions());
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) chunks.push(event.data);
      };
      recorder.onstop = () => {
        clearTimers();
        stopLiveInput();
        if (recordingFailedRef.current) return;
        const recording = new Blob(chunks, {
          type: recorder.mimeType || "audio/webm",
        });
        if (!hasNonSilentCapture(recording.size, audibleFramesRef.current)) {
          setStatus("error");
          setError(
            "We could not hear a clear sentence. Speak closer to the microphone and run the check again.",
          );
          onReadyChange(false);
          return;
        }
        const url = URL.createObjectURL(recording);
        audioUrlRef.current = url;
        if (audioRef.current) audioRef.current.src = url;
        playbackEligibleRef.current = true;
        setStatus("recorded");
        onReadyChange(false);
      };
      recorder.onerror = () => {
        recordingFailedRef.current = true;
        clearTimers();
        stopLiveInput();
        setStatus("error");
        setError("The microphone opened, but the echo sample could not be recorded.");
      };
      setStatus("recording");
      recordingActiveRef.current = true;
      recorder.start();
      countdownRef.current = window.setInterval(() => {
        setSecondsLeft((current) => Math.max(0, current - 1));
      }, 1_000);
      stopTimerRef.current = window.setTimeout(() => {
        stopTimerRef.current = null;
        if (recorder.state !== "inactive") recorder.stop();
      }, 3_000);
    } catch (micError) {
      clearTimers();
      stopLiveInput();
      setStatus("error");
      setError(
        micError instanceof DOMException && micError.name === "NotAllowedError"
          ? "Microphone access is blocked. Allow it in your browser settings, then try again."
          : micError instanceof Error
            ? micError.message
            : "The microphone could not be opened.",
      );
    }
  }, [clearTimers, drawWaveform, onReadyChange, stopLiveInput]);

  useEffect(() => {
    return () => {
      clearTimers();
      stopLiveInput();
      if (audioUrlRef.current) URL.revokeObjectURL(audioUrlRef.current);
    };
  }, [clearTimers, stopLiveInput]);

  const playRecording = async () => {
    if (!audioRef.current) return;
    if (playing) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
      setPlaying(false);
      return;
    }
    setError(null);
    if (audioRef.current.ended) audioRef.current.currentTime = 0;
    setPlaying(true);
    try {
      await audioRef.current.play();
    } catch {
      setPlaying(false);
      setError("The echo sample could not play. Run the check again.");
    }
  };

  return (
    <section aria-labelledby="mic-check-title">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="micro-label">Microphone check</p>
          <h2
            className="mt-2 font-display text-[1.75rem]/[1.02] font-semibold"
            id="mic-check-title"
          >
            Make sure your answer sounds clear.
          </h2>
          <p className="mt-3 max-w-[55ch] text-[0.875rem]/[1.55] text-ink-2">
            Say one clear sentence for three seconds, then listen to the full
            echo. The recording stays in this browser tab.
          </p>
        </div>
        {status === "ready" ? (
          <span className="data-type inline-flex min-h-6 items-center gap-1.5 text-good">
            <Check aria-hidden="true" size={13} strokeWidth={1.5} />
            Mic ready
          </span>
        ) : null}
      </div>

      <div className="mt-6 border-y border-line py-5">
        <canvas
          aria-label="Live microphone input level"
          className="h-14 w-full rounded-[6px] bg-surface"
          ref={canvasRef}
          role="img"
        />
        <div className="mt-4 flex flex-wrap items-center gap-3">
          {status === "idle" || status === "error" ? (
            <button
              className="inline-flex min-h-11 items-center gap-2 rounded-[6px] bg-accent px-4 text-[0.875rem]/5 font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:opacity-90 active:translate-y-px sm:min-h-10"
              onClick={() => void runCheck()}
              type="button"
            >
              <Mic aria-hidden="true" size={16} strokeWidth={1.5} />
              Run mic check
            </button>
          ) : null}
          {status === "requesting" ? (
            <span
              className="inline-flex min-h-10 items-center gap-2 text-[0.875rem]/5 text-ink-2"
              role="status"
            >
              <Mic aria-hidden="true" size={16} strokeWidth={1.5} />
              Waiting for microphone access
            </span>
          ) : null}
          {status === "recording" ? (
            <span
              className="data-type inline-flex min-h-10 items-center gap-2 text-accent"
              role="status"
            >
              <span aria-hidden="true" className="size-2 rounded-full bg-bad" />
              Say something · {secondsLeft}s
            </span>
          ) : null}
          {status === "recorded" || status === "ready" ? (
            <>
              <button
                className="inline-flex min-h-11 items-center gap-2 rounded-[6px] bg-accent px-4 text-[0.875rem]/5 font-medium text-accent-ink transition-[opacity,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:opacity-90 active:translate-y-px sm:min-h-10"
                onClick={() => void playRecording()}
                type="button"
              >
                {playing ? (
                  <Square aria-hidden="true" size={14} strokeWidth={1.5} />
                ) : (
                  <Play aria-hidden="true" size={16} strokeWidth={1.5} />
                )}
                {playing
                  ? "Stop playback"
                  : status === "recorded"
                    ? "Play echo to finish"
                    : "Play echo again"}
              </button>
              <button
                className="inline-flex min-h-11 items-center gap-2 rounded-[6px] border border-line bg-surface px-4 text-[0.875rem]/5 font-medium text-ink transition-[background-color,transform] duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:bg-surface-sunk active:translate-y-px sm:min-h-10"
                onClick={() => void runCheck()}
                type="button"
              >
                <RotateCcw aria-hidden="true" size={15} strokeWidth={1.5} />
                Run again
              </button>
              {status === "recorded" && !playing ? (
                <span
                  className="text-[0.75rem]/5 text-ink-2"
                  role="status"
                >
                  Recording captured. Listen to the full echo to finish the
                  check.
                </span>
              ) : null}
            </>
          ) : null}
        </div>
        {error ? (
          <p
            className="mt-3 flex items-start gap-2 text-[0.875rem]/[1.45] text-bad"
            role="alert"
          >
            <AlertCircle
              aria-hidden="true"
              className="mt-0.5 shrink-0"
              size={16}
              strokeWidth={1.5}
            />
            {error}
          </p>
        ) : null}
        <audio
          className="hidden"
          onEnded={() => {
            if (!playbackEligibleRef.current) return;
            setPlaying(false);
            setStatus("ready");
            onReadyChange(true);
          }}
          onPause={() => setPlaying(false)}
          ref={audioRef}
        />
      </div>
    </section>
  );
}
