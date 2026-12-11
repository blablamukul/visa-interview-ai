"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  CONNECTION_HEARTBEAT_INTERVAL_MS,
  CONNECTION_HEARTBEAT_TIMEOUT_MS,
  connectionQualityForRoundTrip,
  parseConnectionHeartbeatPong,
  serializeConnectionHeartbeat,
} from "@/lib/connection-heartbeat";
import {
  buildRealtimeWebSocketUrl,
  createClientReadyEvent,
  type ConnectionQuality,
  parseRealtimeServerText,
  type RealismLevel,
  type RealtimeClientEvent,
  type RealtimeServerEvent,
  serializeRealtimeClientEvent,
} from "@/lib/realtime-protocol";

export type InterviewConnectionStatus =
  | "idle"
  | "connecting"
  | "connected"
  | "ending"
  | "ended"
  | "error";

export interface InterviewEndSummary {
  sessionId: string;
  partial: boolean;
  reason?: string;
  reportPath?: string;
}

export interface UseInterviewSocketOptions {
  sessionId: string;
  planId?: string;
  token?: string;
  realism: RealismLevel;
  websocketBaseUrl?: string;
  websocketPath?: string;
  onAudio: (pcm16: ArrayBuffer) => void;
  onBargeIn: () => void;
  onOfficerInterruption?: (reason: string) => void;
  onSessionEnding?: () => void;
  onSessionEnded?: (summary: InterviewEndSummary) => void;
}

export interface InterviewSocketControls {
  assistantCaption: string;
  assistantSpeaking: boolean;
  connect: () => void;
  connectionQuality: ConnectionQuality;
  disconnect: () => void;
  endInterview: (
    reason?: Extract<RealtimeClientEvent, { type: "end_interview" }>[
      "reason"
    ],
  ) => void;
  error: string | null;
  sendAudio: (pcm16: ArrayBuffer) => void;
  serverSessionId: string | null;
  setMuted: (muted: boolean) => void;
  status: InterviewConnectionStatus;
  userSpeaking: boolean;
}

interface CallbackRefs {
  onAudio: UseInterviewSocketOptions["onAudio"];
  onBargeIn: UseInterviewSocketOptions["onBargeIn"];
  onOfficerInterruption: UseInterviewSocketOptions["onOfficerInterruption"];
  onSessionEnding: UseInterviewSocketOptions["onSessionEnding"];
  onSessionEnded: UseInterviewSocketOptions["onSessionEnded"];
}

const END_ACK_TIMEOUT_MS = 6_000;

function captionWithCut(text: string): string {
  const trimmed = text.trimEnd();
  if (!trimmed || trimmed.endsWith("—")) {
    return trimmed;
  }
  return `${trimmed} —`;
}

export function useInterviewSocket(
  options: UseInterviewSocketOptions,
): InterviewSocketControls {
  const socketRef = useRef<WebSocket | null>(null);
  const connectedOnceRef = useRef(false);
  const intentionalCloseRef = useRef(false);
  const endedRef = useRef(false);
  const mutedRef = useRef(false);
  const captionRef = useRef("");
  const captionTurnIdRef = useRef<string | undefined>(undefined);
  const captionDoneRef = useRef(false);
  const serverSessionIdRef = useRef<string | null>(null);
  const endTimerRef = useRef<number | null>(null);
  const heartbeatIntervalRef = useRef<number | null>(null);
  const heartbeatTimeoutRef = useRef<number | null>(null);
  const heartbeatSequenceRef = useRef(0);
  const pendingHeartbeatRef = useRef<{
    nonce: string;
    sentAtMs: number;
  } | null>(null);
  const lastRoundTripMsRef = useRef<number | undefined>(undefined);
  const callbacksRef = useRef<CallbackRefs>({
    onAudio: options.onAudio,
    onBargeIn: options.onBargeIn,
    onOfficerInterruption: options.onOfficerInterruption,
    onSessionEnding: options.onSessionEnding,
    onSessionEnded: options.onSessionEnded,
  });

  const [status, setStatus] = useState<InterviewConnectionStatus>("idle");
  const [connectionQuality, setConnectionQuality] =
    useState<ConnectionQuality>("good");
  const [assistantSpeaking, setAssistantSpeaking] = useState(false);
  const [userSpeaking, setUserSpeaking] = useState(false);
  const [assistantCaption, setAssistantCaption] = useState("");
  const [serverSessionId, setServerSessionId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    callbacksRef.current = {
      onAudio: options.onAudio,
      onBargeIn: options.onBargeIn,
      onOfficerInterruption: options.onOfficerInterruption,
      onSessionEnding: options.onSessionEnding,
      onSessionEnded: options.onSessionEnded,
    };
  }, [
    options.onAudio,
    options.onBargeIn,
    options.onOfficerInterruption,
    options.onSessionEnded,
    options.onSessionEnding,
  ]);

  const clearEndTimer = useCallback(() => {
    if (endTimerRef.current !== null) {
      window.clearTimeout(endTimerRef.current);
      endTimerRef.current = null;
    }
  }, []);

  const stopHeartbeat = useCallback(() => {
    if (heartbeatIntervalRef.current !== null) {
      window.clearInterval(heartbeatIntervalRef.current);
      heartbeatIntervalRef.current = null;
    }
    if (heartbeatTimeoutRef.current !== null) {
      window.clearTimeout(heartbeatTimeoutRef.current);
      heartbeatTimeoutRef.current = null;
    }
    pendingHeartbeatRef.current = null;
  }, []);

  const sendHeartbeat = useCallback((socket: WebSocket) => {
    if (
      socket.readyState !== WebSocket.OPEN ||
      pendingHeartbeatRef.current !== null ||
      endedRef.current
    ) {
      return;
    }
    heartbeatSequenceRef.current += 1;
    const nonce = `${heartbeatSequenceRef.current}-${Math.round(performance.now())}`;
    const sentAtMs = performance.now();
    pendingHeartbeatRef.current = { nonce, sentAtMs };
    socket.send(
      serializeConnectionHeartbeat(nonce, lastRoundTripMsRef.current),
    );
    heartbeatTimeoutRef.current = window.setTimeout(() => {
      heartbeatTimeoutRef.current = null;
      if (pendingHeartbeatRef.current?.nonce !== nonce) {
        return;
      }
      pendingHeartbeatRef.current = null;
      setConnectionQuality("poor");
    }, CONNECTION_HEARTBEAT_TIMEOUT_MS);
  }, []);

  const startHeartbeat = useCallback(
    (socket: WebSocket) => {
      stopHeartbeat();
      heartbeatSequenceRef.current = 0;
      lastRoundTripMsRef.current = undefined;
      sendHeartbeat(socket);
      heartbeatIntervalRef.current = window.setInterval(() => {
        sendHeartbeat(socket);
      }, CONNECTION_HEARTBEAT_INTERVAL_MS);
    },
    [sendHeartbeat, stopHeartbeat],
  );

  const handleHeartbeatPong = useCallback((text: string): boolean => {
    const nonce = parseConnectionHeartbeatPong(text);
    if (!nonce) {
      return false;
    }
    const pending = pendingHeartbeatRef.current;
    if (!pending || pending.nonce !== nonce) {
      return true;
    }
    if (heartbeatTimeoutRef.current !== null) {
      window.clearTimeout(heartbeatTimeoutRef.current);
      heartbeatTimeoutRef.current = null;
    }
    const roundTripMs = Math.max(0, performance.now() - pending.sentAtMs);
    pendingHeartbeatRef.current = null;
    lastRoundTripMsRef.current = roundTripMs;
    setConnectionQuality(connectionQualityForRoundTrip(roundTripMs));
    return true;
  }, []);

  const finishSession = useCallback(
    (summary: InterviewEndSummary) => {
      if (endedRef.current) {
        return;
      }
      endedRef.current = true;
      clearEndTimer();
      setAssistantSpeaking(false);
      setUserSpeaking(false);
      setStatus("ended");
      callbacksRef.current.onSessionEnded?.(summary);
    },
    [clearEndTimer],
  );

  const updateCaption = useCallback((event: RealtimeServerEvent) => {
    if (event.type === "assistant_transcript_delta") {
      const startsNewTurn =
        captionDoneRef.current ||
        (event.turnId !== undefined && event.turnId !== captionTurnIdRef.current);
      const next = startsNewTurn
        ? event.delta
        : `${captionRef.current}${event.delta}`;
      captionDoneRef.current = false;
      captionTurnIdRef.current = event.turnId;
      captionRef.current = next;
      setAssistantCaption(next);
      return;
    }
    if (event.type === "assistant_transcript_done") {
      const completed = event.text ?? captionRef.current;
      const next = event.interrupted ? captionWithCut(completed) : completed;
      captionRef.current = next;
      captionTurnIdRef.current = event.turnId ?? captionTurnIdRef.current;
      captionDoneRef.current = true;
      setAssistantCaption(next);
    }
  }, []);

  const handleServerEvent = useCallback(
    (event: RealtimeServerEvent) => {
      switch (event.type) {
        case "session_ready":
          serverSessionIdRef.current = event.sessionId;
          setServerSessionId(event.sessionId);
          return;
        case "vad_state":
          setUserSpeaking(event.active);
          return;
        case "assistant_audio_start":
          setAssistantSpeaking(true);
          return;
        case "assistant_audio_end":
          setAssistantSpeaking(false);
          return;
        case "assistant_transcript_delta":
        case "assistant_transcript_done":
          updateCaption(event);
          return;
        case "user_transcript":
          return;
        case "officer_interruption":
          setUserSpeaking(false);
          callbacksRef.current.onOfficerInterruption?.(event.reason);
          return;
        case "barge_in": {
          setAssistantSpeaking(false);
          const cutCaption = captionWithCut(captionRef.current);
          captionRef.current = cutCaption;
          captionDoneRef.current = true;
          setAssistantCaption(cutCaption);
          callbacksRef.current.onBargeIn();
          return;
        }
        case "connection_quality":
          setConnectionQuality(event.quality);
          return;
        case "session_ending":
          setStatus("ending");
          callbacksRef.current.onSessionEnding?.();
          return;
        case "session_ended":
          stopHeartbeat();
          finishSession({
            sessionId: event.sessionId ?? options.sessionId,
            partial: event.partial,
            reason: event.reason,
            reportPath: event.reportPath,
          });
          intentionalCloseRef.current = true;
          socketRef.current?.close(1000, "session ended");
          return;
        case "error":
          setError(event.message);
          if (event.fatal) {
            stopHeartbeat();
            setStatus("error");
            socketRef.current?.close(1011, "fatal server error");
          }
          return;
      }
    },
    [finishSession, options.sessionId, stopHeartbeat, updateCaption],
  );

  const sendControl = useCallback((event: RealtimeClientEvent) => {
    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(serializeRealtimeClientEvent(event));
    }
  }, []);

  const connect = useCallback(() => {
    if (
      socketRef.current?.readyState === WebSocket.OPEN ||
      socketRef.current?.readyState === WebSocket.CONNECTING
    ) {
      return;
    }

    clearEndTimer();
    stopHeartbeat();
    intentionalCloseRef.current = false;
    connectedOnceRef.current = false;
    endedRef.current = false;
    captionRef.current = "";
    captionTurnIdRef.current = undefined;
    captionDoneRef.current = false;
    setAssistantCaption("");
    setAssistantSpeaking(false);
    setUserSpeaking(false);
    setConnectionQuality("good");
    serverSessionIdRef.current = null;
    setServerSessionId(null);
    setError(null);
    setStatus("connecting");

    const token = options.token?.trim();
    if (!token) {
      setError("An authenticated session is required to start the interview.");
      setStatus("error");
      return;
    }

    let url: string;
    try {
      url = buildRealtimeWebSocketUrl({
        sessionId: options.sessionId,
        planId: options.planId,
        realism: options.realism,
        websocketBaseUrl:
          options.websocketBaseUrl ?? process.env.NEXT_PUBLIC_WS_URL,
        websocketPath: options.websocketPath,
        location: window.location,
      });
    } catch (urlError) {
      setError(
        urlError instanceof Error
          ? urlError.message
          : "The interview connection URL is invalid.",
      );
      setStatus("error");
      return;
    }

    const socket = new WebSocket(url);
    socket.binaryType = "arraybuffer";
    socketRef.current = socket;

    socket.onopen = () => {
      socket.send(JSON.stringify({ type: "authenticate", id_token: token }));
      socket.send(
        serializeRealtimeClientEvent(
          createClientReadyEvent(options.sessionId, mutedRef.current),
        ),
      );
      connectedOnceRef.current = true;
      setStatus("connected");
    };
    socket.onmessage = (message) => {
      if (message.data instanceof ArrayBuffer) {
        callbacksRef.current.onAudio(message.data);
        return;
      }
      if (message.data instanceof Blob) {
        void message.data.arrayBuffer().then((buffer) => {
          if (!endedRef.current) {
            callbacksRef.current.onAudio(buffer);
          }
        });
        return;
      }
      if (typeof message.data === "string") {
        if (handleHeartbeatPong(message.data)) {
          return;
        }
        const event = parseRealtimeServerText(message.data);
        if (event) {
          // The server does not consume control frames until pre-roll finishes.
          // Start RTT sampling with the first live provider-audio event.
          if (
            event.type === "assistant_audio_start" &&
            heartbeatIntervalRef.current === null
          ) {
            startHeartbeat(socket);
          }
          handleServerEvent(event);
        }
      }
    };
    socket.onerror = () => {
      setConnectionQuality("poor");
      setError("The interview connection was interrupted.");
    };
    socket.onclose = () => {
      stopHeartbeat();
      if (socketRef.current === socket) {
        socketRef.current = null;
      }
      if (endedRef.current || intentionalCloseRef.current) {
        return;
      }
      if (connectedOnceRef.current) {
        setError(
          "The connection dropped. Your partial interview is being saved for review.",
        );
        finishSession({
          sessionId: serverSessionIdRef.current ?? options.sessionId,
          partial: true,
          reason: "connection_lost",
        });
        return;
      }
      setStatus("error");
      setError("The interview room could not connect. Check your network, then try again.");
    };
  }, [
    clearEndTimer,
    finishSession,
    handleServerEvent,
    handleHeartbeatPong,
    options.planId,
    options.realism,
    options.sessionId,
    options.token,
    options.websocketBaseUrl,
    options.websocketPath,
    startHeartbeat,
    stopHeartbeat,
  ]);

  const disconnect = useCallback(() => {
    clearEndTimer();
    stopHeartbeat();
    intentionalCloseRef.current = true;
    const socket = socketRef.current;
    socketRef.current = null;
    if (socket) {
      socket.onopen = null;
      socket.onmessage = null;
      socket.onerror = null;
      socket.onclose = null;
      socket.close(1000, "client closed");
    }
    setAssistantSpeaking(false);
    setUserSpeaking(false);
  }, [clearEndTimer, stopHeartbeat]);

  const endInterview = useCallback(
    (
      reason: Extract<RealtimeClientEvent, { type: "end_interview" }>[
        "reason"
      ] = "user_requested",
    ) => {
      if (endedRef.current) {
        return;
      }
      setStatus("ending");
      sendControl({ type: "end_interview", reason });
      clearEndTimer();
      endTimerRef.current = window.setTimeout(() => {
        endTimerRef.current = null;
        socketRef.current?.close(1000, "end acknowledgement timeout");
        finishSession({
          sessionId: serverSessionIdRef.current ?? options.sessionId,
          partial: true,
          reason: "end_acknowledgement_timeout",
        });
      }, END_ACK_TIMEOUT_MS);
    },
    [clearEndTimer, finishSession, options.sessionId, sendControl],
  );

  const sendAudio = useCallback((pcm16: ArrayBuffer) => {
    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN && !mutedRef.current && !endedRef.current) {
      socket.send(pcm16);
    }
  }, []);

  const setMuted = useCallback(
    (muted: boolean) => {
      mutedRef.current = muted;
      sendControl({ type: "set_muted", muted });
    },
    [sendControl],
  );

  useEffect(() => {
    return () => {
      disconnect();
    };
  }, [disconnect]);

  return {
    assistantCaption,
    assistantSpeaking,
    connect,
    connectionQuality,
    disconnect,
    endInterview,
    error,
    sendAudio,
    serverSessionId,
    setMuted,
    status,
    userSpeaking,
  };
}
