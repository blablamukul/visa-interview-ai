import type { Metadata } from "next";

import { RequireAuth } from "@/components/auth/require-auth";
import { ProcessingState } from "@/components/interview/processing-state";

export const metadata: Metadata = {
  title: "Completing your file",
};

interface ProcessingPageProps {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

function firstParam(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

export default async function ProcessingPage({
  searchParams,
}: ProcessingPageProps) {
  const params = await searchParams;
  const sessionId = firstParam(params.session)?.trim() || "pending";
  const answerCountValue = Number(firstParam(params.answers));
  const answerCount =
    Number.isInteger(answerCountValue) && answerCountValue > 0
      ? answerCountValue
      : undefined;

  return (
    <RequireAuth>
      <ProcessingState
        answerCount={answerCount}
        partial={firstParam(params.partial) === "1"}
        sessionId={sessionId}
      />
    </RequireAuth>
  );
}
