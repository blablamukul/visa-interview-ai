# 0006 - Restricted server-side Gemini API key

Date: 2026-07-18
Status: accepted

## Context

Talenoa's proven Gemini Live bridge uses the `google-genai` Developer API client with `GOOGLE_API_KEY`. The PRD permits either this key or a Vertex service account. Reusing an unrelated Talenoa credential would couple environments and violate the new product's secret boundary.

## Decision

- Create a dedicated API key inside `visavoice-gcp-project` with an API-target restriction to `generativelanguage.googleapis.com`.
- Store the key value only as an enabled version of the existing `google-api-key` Secret Manager secret.
- Grant runtime access through the existing per-secret service-account bindings; never expose the key to the frontend or GitHub.
- Reconcile the key restriction and secret presence through the idempotent GCP bootstrap script.
- Suppress both output streams for API-key create/update operations because the gcloud operation result can contain `keyString`; rotate immediately if an operation result is ever exposed.

## Consequences

- VisaVoice keeps Talenoa's tested Gemini Live client shape without sharing Talenoa credentials.
- The key cannot be used against unrelated Google APIs.
- Local and deployed realtime processes can obtain the same credential through controlled secret access, while source control and CI logs contain no key material.
