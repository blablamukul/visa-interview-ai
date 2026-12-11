import type { Metadata } from "next";

import { HistoryPageContent } from "@/components/history/interview-history";

export const metadata: Metadata = {
  title: "Interview history",
  description: "Review past interview sessions, reports, and transcript-linked replay moments.",
};

export default function HistoryPage() {
  return <HistoryPageContent />;
}
