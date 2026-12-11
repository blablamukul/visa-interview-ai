# 0018 - Keep interview planning strict, inspectable, and runnable without a model

Date: 2026-07-18
Status: accepted

## Context

The planner sits between an immutable case-file version and the realtime
officer. It may use a text model, but the realtime prompt must contain only a
small persona-plus-plan scaffold. A provider timeout or malformed structured
response cannot block an interview, and Arjun's planted loan discrepancy must
remain two competing claims rather than being silently collapsed into one
truth.

## Decision

The planner package owns a strict Pydantic `InterviewPlan` schema. It requires:

- the exact case-file ID and version, visa type, persona, and 120–480 second
  budget;
- four to six unique probe areas with rendered questions, follow-up branches,
  explicit `wants`, and the selected question-bank IDs;
- one or two consistency traps;
- a persona-level interruption policy, abrupt closing rule, and concise history
  notes; and
- unique, fully rendered question and trap text with no unresolved
  `{{case.placeholder}}` values or undeclared fields.

`StructuredOutputPlannerProvider` is provider-neutral. Its injected invocation
callable can target Gemini or Azure and may return a JSON object or JSON text.
The response is accepted only when it validates against the strict schema,
matches the server-owned plan/case/version/persona/time-budget/interruption
identity, and uses only eligible matched question-bank entries. Consistency
traps are not part of the provider-owned output schema: the server removes that
property from the structured-output request, composes its canonical traps with
the returned provider-owned fields, and validates the resulting strict plan. A
provider that nevertheless returns a `traps` property violates the boundary and
is validation-failed, so a succeeded invocation never claims that unvalidated
provider trap text was accepted. The redundant `selected_bank_entry_ids`
summary is likewise server-derived from the provider's probe-area references
before strict plan validation.

`InterviewPlanner` always constructs a deterministic rule-based plan before
calling the provider. Provider errors, timeouts, cross-case output, extra
fields, unresolved placeholders, or invalid question IDs return that same
fallback plan. The fallback derives profile archetypes from facts, evaluates
the versioned question-bank trigger language, renders only resolvable case
seams, and ranks risk categories. Its plan ID includes the reserved session ID,
so two starts with identical case inputs persist as distinct plans while their
canonical input/output hashes remain comparable.

Amounts are normalized before matching or trap construction. Indian notation
such as `₹38L`, `INR 38,00,000`, and `0.4 crore` and U.S. dollar notation are
rendered into concise spoken values. For the canonical Arjun conflict, the trap
stores both `₹38 lakh (extracted:<document>)` and `₹40 lakh (user_entered)` and
labels the ground truth as unresolved. The server also owns the direct setup
question and later direct probe question, including both amounts. Provider
variation cannot rewrite those facts or questions because provider output has
no trap field to control. A successful provider call still produces the
variable probe plan, and the server composes the exact trap into the persisted
plan. The judge can therefore evaluate whether the applicant reconciled the
discrepancy without the planner inventing a winner.

The realtime prompt assembler includes only base officer rules, the persona
fragment, and the selected plan JSON. It does not receive the full case file or
full 120-question corpus. `RuntimePlanTracker` provides the current probe,
question context, current `wants`, probe-area transition/typing cues, and trap
answer records without mutating the persisted plan.

Persistence is an injected `PlanRepository` seam. The planner produces a
`PlannerPersistenceRecord` containing tenant/user ownership, reserved session,
exact case and persona versions, canonical input and output hashes, strict plan
JSON, selected question/claim references, immutable model/prompt registry
snapshots, provider/fallback outcome, and the exact rendered officer prompt.
The plan row's input hash describes the logical planner input. A provider
invocation row has a separate input hash over the exact immutable
`PlannerProviderRequest` submitted at the provider seam; it never reuses a hash
derived from provider-selected plan output. `SqlAlchemyPlanRepository` inserts
and flushes the parent ready-plan row, inserts its invocation row, and commits
both in one transaction. Any invocation or commit failure rolls both back. A
repository failure remains fatal: the runtime must not start from an
unpersisted plan.

The SQL loader derives tenant ownership only from the authenticated
`org_id`/`user_id`, loads exactly `CaseFile.current_version`, then resolves every
referenced claim ID inside the same tenant and case. It reconstructs unresolved
domain conflicts from append-only claims instead of trusting denormalized
conflict summaries. Personas, question-bank entries, and planner model/prompt
records are global versioned registries; only active latest versions are loaded
and their exact versions are persisted with the plan.

The configured provider adapter receives one immutable model-role selection.
The API can install a `GoogleGenAIPlannerModelClient` from
`Settings.google_api_key` in app state without exposing the credential. Missing
credentials, a registry kill switch, provider failure, or invalid output all
take the same deterministic fallback path. The current provider deployment ID
for the PRD's logical Gemini Pro planner role is documented separately in ADR
0020.

## Consequences

- Local tests and degraded production can generate reproducible, case-specific
  plans without a model call.
- Model creativity remains available but cannot escape the plan schema or
  select context that the matcher did not authorize. A succeeded provider
  invocation remains valid M2 evidence because the provider generated the
  variable plan fields under a schema that explicitly excludes server-owned
  traps; invocation metadata records `server_canonical_fields: ["traps"]` so
  that composition remains auditable. Fallback-only output is still reported as
  fallback.
- Authenticated planner routes expose persona setup, tenant-scoped preferences,
  plan creation, and tenant-scoped plan lookup without accepting tenant IDs from
  request data.
- The planner package owns its SQL/API integration modules but not shared ORM
  models, migrations, app factories, or router mounting.
- The realtime integration consumes the persisted plan and creates one
  `RuntimePlanTracker` per session.
