"use client";

import { Pause, Play } from "lucide-react";
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { useAuthToken } from "@/components/auth/auth-provider";
import {
  type AudioReference,
  fetchReportAudio,
  formatReportTimestamp,
  ReportApiError,
} from "@/lib/report-api";

type PlaybackStatus = "idle" | "loading" | "playing" | "paused" | "error";

interface PlaybackContextValue {
  activeId: string | null;
  error: string | null;
  play: (reference: AudioReference) => Promise<void>;
  progress: number;
  status: PlaybackStatus;
  toggle: (reference: AudioReference) => Promise<void>;
}

const PlaybackContext = createContext<PlaybackContextValue | null>(null);

export function ReportPlaybackProvider({ children }: { children: ReactNode }) {
  const { idToken, refreshIdToken } = useAuthToken();
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const objectUrlRef = useRef<string | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const requestVersionRef = useRef(0);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [status, setStatus] = useState<PlaybackStatus>("idle");
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const ensureAudio = useCallback((): HTMLAudioElement => {
    if (audioRef.current) return audioRef.current;
    const audio = new Audio();
    audio.preload = "auto";
    audio.addEventListener("timeupdate", () => {
      setProgress(
        Number.isFinite(audio.duration) && audio.duration > 0
          ? Math.min(1, audio.currentTime / audio.duration)
          : 0,
      );
    });
    audio.addEventListener("ended", () => {
      setStatus("idle");
      setProgress(1);
    });
    audio.addEventListener("error", () => {
      setStatus("error");
      setError("This audio moment could not be played.");
    });
    audioRef.current = audio;
    return audio;
  }, []);

  const stopCurrent = useCallback(async () => {
    const audio = audioRef.current;
    if (audio && !audio.paused) {
      await fadeAudio(audio, 100);
      audio.pause();
    }
    if (audio) {
      audio.currentTime = 0;
      audio.volume = 1;
      audio.removeAttribute("src");
      audio.load();
    }
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = null;
    }
  }, []);

  const loadBlob = useCallback(
    async (reference: AudioReference): Promise<Blob> => {
      if (!idToken) {
        throw new ReportApiError("Sign in again to play this moment.", {
          code: "authentication_required",
          status: 401,
        });
      }
      try {
        return await fetchReportAudio({ path: reference.path, idToken });
      } catch (loadError) {
        if (loadError instanceof ReportApiError && loadError.status === 401) {
          const refreshed = await refreshIdToken();
          if (refreshed) {
            return fetchReportAudio({ path: reference.path, idToken: refreshed });
          }
        }
        throw loadError;
      }
    },
    [idToken, refreshIdToken],
  );

  const play = useCallback(
    async (reference: AudioReference) => {
      const audio = ensureAudio();
      if (
        activeIdRef.current === reference.id &&
        (status === "playing" || status === "loading")
      ) {
        return;
      }
      if (activeIdRef.current === reference.id && status === "paused") {
        await audio.play();
        setStatus("playing");
        return;
      }

      requestVersionRef.current += 1;
      const requestVersion = requestVersionRef.current;
      setError(null);
      setStatus("loading");
      setProgress(0);
      await stopCurrent();
      activeIdRef.current = reference.id;
      setActiveId(reference.id);
      try {
        const blob = await loadBlob(reference);
        if (requestVersion !== requestVersionRef.current) return;
        const objectUrl = URL.createObjectURL(blob);
        objectUrlRef.current = objectUrl;
        audio.src = objectUrl;
        audio.volume = 1;
        await audio.play();
        setStatus("playing");
      } catch (playError) {
        if (requestVersion !== requestVersionRef.current) return;
        setStatus("error");
        setError(
          playError instanceof Error
            ? playError.message
            : "This audio moment could not be played.",
        );
      }
    },
    [ensureAudio, loadBlob, status, stopCurrent],
  );

  const toggle = useCallback(
    async (reference: AudioReference) => {
      const audio = ensureAudio();
      if (activeIdRef.current === reference.id && status === "playing") {
        audio.pause();
        setStatus("paused");
        return;
      }
      await play(reference);
    },
    [ensureAudio, play, status],
  );

  useEffect(() => {
    return () => {
      requestVersionRef.current += 1;
      const audio = audioRef.current;
      audio?.pause();
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current);
    };
  }, []);

  const value = useMemo(
    () => ({ activeId, error, play, progress, status, toggle }),
    [activeId, error, play, progress, status, toggle],
  );
  return (
    <PlaybackContext.Provider value={value}>{children}</PlaybackContext.Provider>
  );
}

export function ReportAudioPlayer({ reference }: { reference: AudioReference }) {
  const playback = useReportPlayback();
  const active = playback.activeId === reference.id;
  const playing = active && playback.status === "playing";
  const loading = active && playback.status === "loading";
  const progress = active ? playback.progress : 0;

  return (
    <div className="mt-3">
      <div className="flex min-h-11 items-center gap-3 rounded-lg border border-line bg-surface px-2.5 py-1.5 sm:min-h-10">
        <button
          aria-busy={loading}
          aria-disabled={loading}
          aria-label={
            loading
              ? "Loading this moment"
              : playing
                ? "Pause this moment"
                : "Play this moment"
          }
          aria-pressed={playing}
          className="grid size-8 shrink-0 place-items-center rounded-full bg-accent text-accent-ink transition-[background-color,transform,opacity] duration-150 ease-out hover:bg-[#15342D] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring active:scale-[0.98] aria-disabled:pointer-events-none aria-disabled:opacity-40"
          onClick={() => {
            if (!loading) void playback.toggle(reference);
          }}
          onKeyDown={(event) => {
            if (event.code === "Space" && !loading) {
              event.preventDefault();
              void playback.toggle(reference);
            }
          }}
          type="button"
        >
          {playing ? (
            <Pause aria-hidden="true" size={14} strokeWidth={1.5} />
          ) : (
            <Play aria-hidden="true" className="ml-px" size={14} strokeWidth={1.5} />
          )}
        </button>
        <div
          aria-hidden="true"
          className="flex h-7 min-w-0 flex-1 items-center gap-px overflow-hidden"
        >
          {reference.peaks.map((peak, index) => {
            const played = index / reference.peaks.length <= progress;
            return (
              <span
                className={played ? "bg-accent" : "bg-line-strong"}
                key={`${reference.id}-${index}`}
                style={{ height: `${Math.max(12, peak)}%`, width: "2px" }}
              />
            );
          })}
        </div>
        <span className="shrink-0 font-mono text-[11px]/[16px] text-ink-2 tabular">
          {formatReportTimestamp(reference.start_ms)}–
          {formatReportTimestamp(reference.end_ms)}
        </span>
      </div>
      {active && playback.error ? (
        <p aria-live="polite" className="mt-1.5 text-[13px]/[18px] text-bad">
          {playback.error}
        </p>
      ) : null}
    </div>
  );
}

export function useReportPlayback(): PlaybackContextValue {
  const value = useContext(PlaybackContext);
  if (!value) throw new Error("ReportAudioPlayer requires ReportPlaybackProvider");
  return value;
}

export async function fadeAudio(
  audio: HTMLAudioElement,
  durationMs: number,
): Promise<void> {
  if (audio.paused || audio.volume <= 0) return;
  const initialVolume = audio.volume;
  const started = performance.now();
  await new Promise<void>((resolve) => {
    const step = (now: number) => {
      const progress = Math.min(1, (now - started) / durationMs);
      audio.volume = initialVolume * (1 - progress);
      if (progress >= 1) {
        resolve();
        return;
      }
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  });
}
