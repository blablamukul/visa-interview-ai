"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";

import { useAuthToken } from "@/components/auth/auth-provider";
import { useAudioCapture } from "@/hooks/useAudioCapture";
import { useAudioPlayback } from "@/hooks/useAudioPlayback";
import {
  type InterviewEndSummary,
  useInterviewSocket,
} from "@/hooks/useInterviewSocket";
import { consumeInterviewEntry } from "@/lib/interview-entry";
import type { RealismLevel } from "@/lib/realtime-protocol";

import { EndInterviewDialog } from "./end-interview-dialog";
import { InterviewControls } from "./interview-controls";
import styles from "./interview-room.module.css";
import { PresenceIndicator } from "./presence-indicator";
import { VoiceLevelMeter } from "./voice-level-meter";

interface InterviewRoomProps {
  planId?: string;
  processingHref?: string;
  realism?: RealismLevel;
  sessionId: string;
  websocketBaseUrl?: string;
  websocketPath?: string;
}

const INTERRUPTION_GLOW_MS = 1_000;
const PLAYBACK_START_TIMEOUT_MS = 3_000;

type EntryMode = "auto" | "checking" | "manual";

function formatElapsed(totalSeconds: number): string {
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function processingUrl(
  baseHref: string,
  summary: InterviewEndSummary,
): string {
  const safeBase = summary.reportPath?.startsWith("/")
    ? summary.reportPath
    : baseHref;
  const separator = safeBase.includes("?") ? "&" : "?";
  const params = new URLSearchParams({ session: summary.sessionId });
  if (summary.partial) {
    params.set("partial", "1");
  }
  return `${safeBase}${separator}${params.toString()}`;
}

export function InterviewRoom({
  planId,
  processingHref = "/interview/processing",
  realism = "standard",
  sessionId,
  websocketBaseUrl,
  websocketPath,
}: InterviewRoomProps) {
  const router = useRouter();
  const { idToken } = useAuthToken();
  const endSummaryRef = useRef<InterviewEndSummary | null>(null);
  const interruptionTimerRef = useRef<number | null>(null);
  const playbackStartupTimerRef = useRef<number | null>(null);
  const transitionTimerRef = useRef<number | null>(null);
  const transitionStartedRef = useRef(false);
  const userEndRequestedRef = useRef(false);
  const remoteEndHandledRef = useRef(false);
  const startedAtRef = useRef<number | null>(null);
  const startupInFlightRef = useRef(false);
  const entryCheckedSessionRef = useRef<string | null>(null);
  const [entryMode, setEntryMode] = useState<EntryMode>("checking");
  const [browserReady, setBrowserReady] = useState(false);
  const [browserStarting, setBrowserStarting] = useState(false);
  const [browserStartupError, setBrowserStartupError] = useState<string | null>(
    null,
  );
  const [endDialogOpen, setEndDialogOpen] = useState(false);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [interruptionActive, setInterruptionActive] = useState(false);

  const {
    clear: clearPlayback,
    close: closePlayback,
    isPlaying: playbackIsPlaying,
    level: playbackLevel,
    play: playAudio,
    prepare: preparePlayback,
    runAfterDrain,
  } = useAudioPlayback();
  const handleSessionEnded = useCallback((summary: InterviewEndSummary) => {
    endSummaryRef.current = summary;
  }, []);
  const handleOfficerInterruption = useCallback(() => {
    if (interruptionTimerRef.current !== null) {
      window.clearTimeout(interruptionTimerRef.current);
    }
    setInterruptionActive(true);
    interruptionTimerRef.current = window.setTimeout(() => {
      interruptionTimerRef.current = null;
      setInterruptionActive(false);
    }, INTERRUPTION_GLOW_MS);
  }, []);
  const {
    assistantSpeaking,
    connect,
    connectionQuality,
    endInterview,
    error: socketError,
    sendAudio,
    serverSessionId,
    setMuted: setSocketMuted,
    status: connectionStatus,
  } = useInterviewSocket({
    sessionId,
    planId,
    token: idToken ?? undefined,
    realism,
    websocketBaseUrl,
    websocketPath,
    onAudio: playAudio,
    onBargeIn: clearPlayback,
    onOfficerInterruption: handleOfficerInterruption,
    onSessionEnded: handleSessionEnded,
  });
  const {
    isCapturing,
    isMuted,
    level: captureLevel,
    setMuted: setCaptureMuted,
    start: startCapture,
    stop: stopCapture,
  } = useAudioCapture(sendAudio);

  useEffect(() => {
    if (entryCheckedSessionRef.current === sessionId) {
      return;
    }
    entryCheckedSessionRef.current = sessionId;
    setEntryMode(
      consumeInterviewEntry(window.sessionStorage, sessionId)
        ? "auto"
        : "manual",
    );
  }, [sessionId]);

  const startInterview = useCallback(async () => {
    if (
      !idToken ||
      startupInFlightRef.current ||
      connectionStatus === "connecting" ||
      connectionStatus === "connected"
    ) {
      return;
    }

    startupInFlightRef.current = true;
    setBrowserStarting(true);
    setBrowserStartupError(null);
    userEndRequestedRef.current = false;
    remoteEndHandledRef.current = false;
    transitionStartedRef.current = false;
    endSummaryRef.current = null;
    startedAtRef.current = null;
    setElapsedSeconds(0);

    try {
      // Invoke playback preparation synchronously so a recovery-button click
      // retains its browser user activation while microphone setup continues.
      const playbackPreparation: Promise<Error | null> = preparePlayback()
        .then(() => null)
        .catch((error: unknown) =>
          error instanceof Error
            ? error
            : new Error("Interview audio playback could not start."),
        );
      await startCapture();
      const playbackTimeout = new Promise<Error>((resolve) => {
        playbackStartupTimerRef.current = window.setTimeout(() => {
          playbackStartupTimerRef.current = null;
          resolve(
            new Error(
              "Your browser paused interview audio. Try again to continue.",
            ),
          );
        }, PLAYBACK_START_TIMEOUT_MS);
      });
      const playbackError = await Promise.race([
        playbackPreparation,
        playbackTimeout,
      ]);
      if (playbackStartupTimerRef.current !== null) {
        window.clearTimeout(playbackStartupTimerRef.current);
        playbackStartupTimerRef.current = null;
      }
      if (playbackError) {
        throw playbackError;
      }
      setBrowserReady(true);
      connect();
    } catch (startError) {
      setBrowserReady(false);
      await stopCapture();
      await closePlayback();
      setBrowserStartupError(
        startError instanceof Error
          ? startError.message
          : "The interview room could not start in this browser.",
      );
    } finally {
      startupInFlightRef.current = false;
      setBrowserStarting(false);
    }
  }, [
    closePlayback,
    connect,
    connectionStatus,
    idToken,
    preparePlayback,
    startCapture,
    stopCapture,
  ]);

  useEffect(() => {
    if (
      !idToken ||
      entryMode !== "auto" ||
      browserReady ||
      browserStarting ||
      browserStartupError ||
      connectionStatus !== "idle"
    ) {
      return;
    }

    // Scheduling one task out lets React's development effect replay finish
    // before browser audio and microphone resources are requested.
    const bootstrapTimer = window.setTimeout(() => {
      void startInterview();
    }, 0);
    return () => window.clearTimeout(bootstrapTimer);
  }, [
    browserReady,
    browserStarting,
    browserStartupError,
    entryMode,
    idToken,
    connectionStatus,
    startInterview,
  ]);

  const setMuted = useCallback(
    (muted: boolean) => {
      setCaptureMuted(muted);
      setSocketMuted(muted);
    },
    [setCaptureMuted, setSocketMuted],
  );
  const retryConnection = useCallback(() => connect(), [connect]);

  const closeEndDialog = useCallback(() => setEndDialogOpen(false), []);
  const openEndDialog = useCallback(() => setEndDialogOpen(true), []);

  const confirmEnd = useCallback(() => {
    setEndDialogOpen(false);
    userEndRequestedRef.current = true;
    void stopCapture();
    clearPlayback();
    endInterview("user_requested");
  }, [clearPlayback, endInterview, stopCapture]);

  useEffect(() => {
    if (connectionStatus !== "connected" || startedAtRef.current !== null) {
      return;
    }
    startedAtRef.current = Date.now();
    const updateElapsed = () => {
      if (startedAtRef.current !== null) {
        setElapsedSeconds(
          Math.max(0, Math.floor((Date.now() - startedAtRef.current) / 1_000)),
        );
      }
    };
    updateElapsed();
    const timer = window.setInterval(updateElapsed, 1_000);
    return () => window.clearInterval(timer);
  }, [connectionStatus]);

  useEffect(() => {
    if (
      connectionStatus !== "ending" ||
      userEndRequestedRef.current ||
      remoteEndHandledRef.current
    ) {
      return;
    }
    remoteEndHandledRef.current = true;
    void stopCapture();
    runAfterDrain(() => {
      endInterview("officer_completed");
    });
  }, [
    connectionStatus,
    endInterview,
    runAfterDrain,
    stopCapture,
  ]);

  useEffect(() => {
    if (connectionStatus !== "ended" || transitionStartedRef.current) {
      return;
    }
    transitionStartedRef.current = true;
    void stopCapture();
    runAfterDrain(() => {
      transitionTimerRef.current = window.setTimeout(() => {
        transitionTimerRef.current = null;
        const summary = endSummaryRef.current ?? {
          sessionId: serverSessionId ?? sessionId,
          partial: true,
          reason: "client_session_end",
        };
        void closePlayback();
        router.replace(processingUrl(processingHref, summary));
      }, 800);
    });
  }, [
    closePlayback,
    connectionStatus,
    processingHref,
    router,
    runAfterDrain,
    serverSessionId,
    sessionId,
    stopCapture,
  ]);

  useEffect(() => {
    return () => {
      if (interruptionTimerRef.current !== null) {
        window.clearTimeout(interruptionTimerRef.current);
      }
      if (playbackStartupTimerRef.current !== null) {
        window.clearTimeout(playbackStartupTimerRef.current);
      }
      if (transitionTimerRef.current !== null) {
        window.clearTimeout(transitionTimerRef.current);
      }
    };
  }, []);

  const elapsed = formatElapsed(elapsedSeconds);
  const officerSpeaking = assistantSpeaking || playbackIsPlaying;
  const displayedError = browserStartupError ?? socketError;
  const activeSession =
    connectionStatus === "connected" || connectionStatus === "ending";
  const dialogVisible = endDialogOpen && activeSession;
  const microphoneLabel = browserStartupError
    ? "Mic unavailable"
    : isCapturing
      ? isMuted
        ? "Mic off"
        : "Mic on"
      : "Mic starting";

  return (
    <main
      aria-busy={
        entryMode === "checking" ||
        browserStarting ||
        connectionStatus === "connecting"
      }
      className={styles.room}
      data-testid="interview-room"
      id="main-content"
    >
      <div
        aria-hidden={dialogVisible ? true : undefined}
        className={styles.roomContent}
        data-interview-content=""
        inert={dialogVisible ? true : undefined}
      >
        <header className={styles.topRail}>
          <h1 className="sr-only">F1 visa interview simulation</h1>
          <button
            className={styles.endButton}
            data-testid="end-control"
            disabled={!activeSession}
            onClick={openEndDialog}
            type="button"
          >
            End interview
          </button>
        </header>

        <section aria-label="Consular officer presence" className={styles.stage}>
          <PresenceIndicator
            interrupted={interruptionActive}
            level={officerSpeaking ? playbackLevel : 0}
            speaking={officerSpeaking}
          />

          {entryMode === "checking" ? (
            <p className={styles.stageMessage} role="status">
              Preparing the interview window
            </p>
          ) : browserStarting ? (
            <p className={styles.stageMessage} role="status">
              Opening the interview window
            </p>
          ) : displayedError ? (
            <div className={styles.errorBlock} role="alert">
              <p>{displayedError}</p>
              {browserStartupError ? (
                <button
                  className={styles.recoveryButton}
                  data-testid="startup-retry"
                  onClick={() => void startInterview()}
                  type="button"
                >
                  Try browser setup again
                </button>
              ) : connectionStatus === "error" ? (
                <button
                  className={styles.recoveryButton}
                  data-testid="connection-retry"
                  onClick={retryConnection}
                  type="button"
                >
                  Try connection again
                </button>
              ) : null}
            </div>
          ) : entryMode === "manual" && !browserReady ? (
            <div className={styles.errorBlock}>
              <p role="status">
                Start the microphone and officer audio when you are ready.
              </p>
              <button
                className={styles.recoveryButton}
                data-testid="startup-retry"
                onClick={() => void startInterview()}
                type="button"
              >
                Start interview
              </button>
            </div>
          ) : null}
        </section>

        <VoiceLevelMeter level={captureLevel} muted={isMuted} />

        <footer className={styles.bottomRail}>
          <InterviewControls
            connectionQuality={connectionQuality}
            connectionStatus={connectionStatus}
            elapsed={elapsed}
            microphoneInteractive={isCapturing}
            microphoneLabel={microphoneLabel}
            muted={isMuted}
            onMutedChange={setMuted}
          />
        </footer>
      </div>

      <EndInterviewDialog
        onCancel={closeEndDialog}
        onConfirm={confirmEnd}
        open={dialogVisible}
      />
    </main>
  );
}
