import type { Metadata } from "next";

import { CorpusCuration } from "@/components/admin/corpus-curation";

export const metadata: Metadata = {
  title: "Corpus curation",
};

export default function AdminCorpusPage() {
  return <CorpusCuration />;
}
