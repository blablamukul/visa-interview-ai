import type { InterviewConnectionStatus } from "@/hooks/useInterviewSocket";
import type { ConnectionQuality } from "@/lib/realtime-protocol";

import { ConnectionChip } from "./connection-chip";

interface InterviewControlsProps {
  connectionQuality: ConnectionQuality;
  connectionStatus: InterviewConnectionStatus;
  elapsed: string;
  microphoneInteractive: boolean;
  microphoneLabel: string;
  muted: boolean;
  onMutedChange: (muted: boolean) => void;
}

export function InterviewControls({
  connectionQuality,
  connectionStatus,
  elapsed,
  microphoneInteractive,
  microphoneLabel,
  muted,
  onMutedChange,
}: InterviewControlsProps) {
  return (
    <div className="flex min-h-11 w-full flex-nowrap items-center justify-center whitespace-nowrap font-mono text-[11px]/[16px] text-window-muted tabular sm:text-[12px]/[18px]">
      <time aria-label={`Elapsed time ${elapsed}`} dateTime={`PT${elapsed.replace(":", "M")}S`}>
        {elapsed}
      </time>
      <span aria-hidden="true" className="px-2 text-window-muted sm:px-3">
        ·
      </span>
      <ConnectionChip quality={connectionQuality} status={connectionStatus} />
      <span aria-hidden="true" className="px-2 text-window-muted sm:px-3">
        ·
      </span>
      <button
        aria-label={
          microphoneInteractive
            ? muted
              ? "Unmute microphone"
              : "Mute microphone"
            : microphoneLabel
        }
        aria-pressed={microphoneInteractive ? muted : undefined}
        className="min-h-11 rounded-[6px] px-1 text-window-muted transition-colors duration-150 ease-[cubic-bezier(0.2,0,0,1)] hover:text-window-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-window-text disabled:text-window-muted"
        data-testid="mute-control"
        disabled={!microphoneInteractive}
        onClick={() => onMutedChange(!muted)}
        type="button"
      >
        {microphoneLabel}
      </button>
    </div>
  );
}
