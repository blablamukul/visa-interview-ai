import type { InterviewConnectionStatus } from "@/hooks/useInterviewSocket";
import type { ConnectionQuality } from "@/lib/realtime-protocol";

interface ConnectionChipProps {
  quality: ConnectionQuality;
  status: InterviewConnectionStatus;
}

function connectionLabel(
  status: InterviewConnectionStatus,
  quality: ConnectionQuality,
): string {
  if (status === "connecting") {
    return "Connecting";
  }
  if (status === "ending") {
    return "Closing";
  }
  if (status === "error") {
    return "Connection lost";
  }
  if (status === "ended") {
    return "Session ended";
  }
  if (status === "connected" && quality === "poor") {
    return "Connection poor";
  }
  if (status === "connected" && quality === "degraded") {
    return "Connection unstable";
  }
  if (status === "connected") {
    return "Connected";
  }
  return "Waiting";
}

export function ConnectionChip({ quality, status }: ConnectionChipProps) {
  const label = connectionLabel(status, quality);
  const accessibleLabel = label.startsWith("Connection ")
    ? label
    : `Connection ${label.toLowerCase()}`;

  return (
    <span
      aria-label={accessibleLabel}
      className="inline-flex items-center gap-1.5 text-window-muted"
      data-testid="connection-status"
      role="status"
    >
      <span
        aria-hidden="true"
        className="size-1 rounded-[6px] bg-current opacity-70"
      />
      {label}
    </span>
  );
}
