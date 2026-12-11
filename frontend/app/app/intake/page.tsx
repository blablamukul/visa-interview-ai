import type { Metadata } from "next";

import { IntakeWizard } from "@/components/intake/intake-wizard";

export const metadata: Metadata = {
  title: "Build your case file",
  description:
    "Upload documents, confirm extracted details, and complete the profile used for F1 visa interview practice.",
};

export default function IntakePage() {
  return <IntakeWizard />;
}
