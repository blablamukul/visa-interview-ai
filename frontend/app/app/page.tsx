import type { Metadata } from "next";

import { DashboardHistoryPreview } from "@/components/history/interview-history";
import { AppJourney } from "@/components/pre-interview/app-journey";

export const metadata: Metadata = {
  title: "Workspace",
};

function firstParam(value: string | string[] | undefined): string | undefined {
  const first = Array.isArray(value) ? value[0] : value;
  return first?.trim() || undefined;
}

export default async function AppPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  return (
    <>
      <AppJourney pendingReportId={firstParam(params.pending_report)} />
      <DashboardHistoryPreview />
    </>
  );
}
