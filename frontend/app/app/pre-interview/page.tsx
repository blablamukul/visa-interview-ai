import type { Metadata } from "next";

import { PreInterviewSetup } from "@/components/pre-interview/pre-interview-setup";

export const metadata: Metadata = {
  title: "Prepare your interview",
  description: "Choose an officer, realism level, and check your microphone.",
};

export default function PreInterviewPage() {
  return <PreInterviewSetup />;
}
