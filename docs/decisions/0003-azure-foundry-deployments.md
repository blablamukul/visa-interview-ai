# 0003 - Azure AI Foundry deployment mapping

Date: 2026-07-18
Status: accepted

## Context

The realtime and judge roles must be swappable through the model registry. Azure AI Foundry deployment names are operator-controlled identifiers and must not be inferred from friendly model aliases.

## Decision

Use the existing Azure AI Foundry resource `mukul-mkqjyus2-swedencentral` in resource group `openai`, region `swedencentral`, under the authenticated Microsoft Azure Sponsorship subscription.

Persist this exact deployment mapping in the GCP secret `azure-openai-deployments`:

| Runtime role | Azure deployment |
| --- | --- |
| Realtime default | `gpt-realtime-2.1` |
| Realtime mini | `gpt-realtime-2.1-mini` |
| Realtime alternate | `gpt-realtime-2` |
| Judge default | `gpt-5.6-sol` |

The Foundry endpoint and access key are stored only as Secret Manager versions in `azure-openai-endpoint` and `azure-openai-api-key`. They are never committed or printed by bootstrap/deploy tooling.

## Consequences

- The PRD's generic mini alias resolves to the actual deployment name `gpt-realtime-2.1-mini`.
- M1 latency tests can identify both the logical model and exact Foundry deployment.
- Credential rotation adds new Secret Manager versions without changing application code.

