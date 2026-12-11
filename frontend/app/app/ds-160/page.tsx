import type { Metadata } from "next";

import { Ds160Workspace } from "@/components/ds160/ds160-workspace";

export const metadata: Metadata = {
  title: "DS-160 interview record",
  description:
    "Model selected DS-160 answers for case-grounded F-1 interview practice.",
};

export default function Ds160Page() {
  return <Ds160Workspace />;
}
