import type { Metadata } from "next";

import { RequireAuth } from "@/components/auth/require-auth";
import { InterviewRoom } from "@/components/interview/interview-room";
import type { RealismLevel } from "@/lib/realtime-protocol";

export const metadata: Metadata = {
  title: "Interview room",
  description: "Live F1 visa interview practice simulation.",
};

interface InterviewPageProps {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

function firstParam(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

function realismParam(value: string | undefined): RealismLevel {
  if (value === "clean" || value === "full_consulate") {
    return value;
  }
  return "standard";
}

function websocketPathParam(value: string | undefined): string | undefined {
  const path = value?.trim();
  return path?.startsWith("/ws/") ? path : undefined;
}

function planIdParam(value: string | undefined): string | undefined {
  const planId = value?.trim();
  return planId && /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/.test(planId)
    ? planId
    : undefined;
}

export default async function InterviewPage({ searchParams }: InterviewPageProps) {
  const params = await searchParams;
  const sessionId = firstParam(params.session)?.trim() || "m1-neutral";
  const planId = planIdParam(firstParam(params.plan));
  const websocketPath = websocketPathParam(firstParam(params.ws_path));
  const realism = realismParam(firstParam(params.realism));

  return (
    <RequireAuth>
      <InterviewRoom
        planId={planId}
        realism={realism}
        sessionId={sessionId}
        websocketPath={websocketPath}
      />
    </RequireAuth>
  );
}
