import type { Metadata } from "next";

import { RequireAuth } from "@/components/auth/require-auth";
import { ResultsScreen } from "@/components/results/results-screen";

export const metadata: Metadata = {
  title: "Simulation report",
};

export default async function ReportPage({
  params,
}: {
  params: Promise<{ sessionId: string }>;
}) {
  const { sessionId } = await params;
  return (
    <RequireAuth>
      <ResultsScreen sessionId={sessionId} />
    </RequireAuth>
  );
}
