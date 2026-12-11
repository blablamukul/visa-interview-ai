# 0016 - Source and validate the F1 question-bank corpus

Date: 2026-07-18
Status: accepted

## Context

M2 requires at least 120 curated F1 interview questions across study plans,
university choice, academics, finances, sponsor credibility, post-study intent,
ties, prior refusals, and work history. The bank is not a static interview
script. The planner must select a small case-grounded subset, branch on the
applicant's answers, and map observed risks to the five versioned scoring
dimensions.

Public interview-question pages vary significantly in quality. Official
guidance describes the decision areas but does not provide a realistic corpus;
applicant debriefs provide realistic sequencing but are anecdotal, may be
incomplete, and cannot be copied as product content. The corpus also needs
stable machine-readable contracts so that future bulk edits cannot silently
remove a category, break a trigger, or dilute the mock-profile probes.

## Decision

Commit the first curated corpus as
`backend/backend/data/question_bank_f1_v1.json`. It contains exactly 120
version-1 active F1 entries with this full shape:

- stable `id`, `visa_type`, `category`, `version`, and `active` fields;
- original `question_text` and a human-readable `intent`;
- structured `trigger_conditions` with `all` and `any` predicate lists;
- at least two conditional `follow_up_chains` per entry;
- signal-to-rubric `red_flag_mappings` using only the five PRD dimensions;
- difficulty from 1 through 5 and one or more case-derived archetypes; and
- `source_metadata` naming the source families and asserting rewritten
  synthesis rather than copied language.

The category distribution is intentionally weighted toward the areas that
need deeper numerical or consistency branching:

| Category | Entries |
|---|---:|
| Study plans | 12 |
| University choice | 14 |
| Academics | 14 |
| Finances | 16 |
| Sponsor | 12 |
| Post-study intent | 14 |
| Ties | 14 |
| Prior refusal | 12 |
| Work | 12 |
| **Total** | **120** |

### Source families

Use sources as theme and risk-area evidence, never as text to reproduce.

Authoritative foundations:

- U.S. Department of State, Student Visa:
  <https://travel.state.gov/content/travel/en/us-visas/study/student-visa.html>
- U.S. Department of State Foreign Affairs Manual, student-visa guidance:
  <https://fam.state.gov/FAM/09FAM/09FAM040205.html>
- USCIS Policy Manual, F-1 students:
  <https://www.uscis.gov/policy-manual/volume-2-part-f-chapter-2>
- EducationUSA, Your Visa Interview:
  <https://educationusa.state.gov/your-5-steps-us-study/apply-your-student-visa/short-interview>

University international-office guidance:

- Texas State University F-1 student-visa guidance:
  <https://www.international.txst.edu/international-student-and-scholar-services/travel-and-visa-information/f-1-student-visa.html>
- San Diego State University, ten interview points:
  <https://isss.sdsu.edu/f1-visa/10-points-to-remember-f1>
- Northeastern University F-1 visa guidance:
  <https://international.northeastern.edu/ogs/new-students/obtaining-f-1-status/applying-for-an-f-1-visa/>
- University of Southern California visa guidance:
  <https://ois.usc.edu/students/newly-admitted/apply-for-a-u-s-visa/>
- Whitman College F-1 interview tips:
  <https://www.whitman.edu/campus-life/international-student-and-scholar-support/international-student-services/visas/travel-and-reentry/f-1-visa-interview-tips>

Experience and debrief families used for recurring question patterns:

- Immihelp approved and refused F1 experience reports:
  <https://www.immihelp.com/experiences/post/f1-visa-interview-experience-chennai-558758/>
  and <https://www.immihelp.com/experiences/post/f1-visa-rejected-589987/>
- VisaJourney F1 interview debriefs:
  <https://www.visajourney.com/forums/topic/833395-how-was-your-f1-visa-interview/>
- Shiksha interview-experience compilation:
  <https://www.shiksha.com/studyabroad/f1-visa-interview-experience-applycontent61339>
- Business Standard approved/refused interview examples:
  <https://www.business-standard.com/finance/personal-finance/inside-the-f-1-visa-interview-what-gets-students-approved-or-rejected-125062000161_1.html>
- Public r/f1visa discussions and public video debriefs were used only to
  identify repeated sequencing themes such as course specifics, sponsor
  occupation, current work, relatives, and changes after a refusal.

No entry stores source quotations. Every question and follow-up is newly
written for VisaVoice, and source metadata records only a family-level
provenance classification.

### Case grounding and triggers

Placeholders use dotted case-field seams such as `{{admission.program}}` and
`{{finances.first_year_cost}}`. The planner must resolve them from the exact
immutable case-file version attached to the session. An entry must be skipped
if a required placeholder cannot be resolved; the runtime must never read the
entire case file into the officer prompt merely to satisfy a placeholder.

Trigger predicates support a deliberately small vocabulary: `exists`,
`is_true`, `equals`, `greater_than`, `greater_than_or_equal`, `equals_field`,
`not_equals_field`, and `conflict_exists`. All predicates in `all` must match;
when `any` is non-empty, at least one predicate in it must match. This keeps
selection deterministic and inspectable without embedding executable code in
the content file.

The corpus includes one explicit `planted_financial_conflict` entry. It is
eligible only when the versioned case file contains conflicting education-loan
claims. Its follow-ups preserve both the document amount and user-entered
amount rather than silently choosing one as ground truth. This is the M2
end-to-end trap for Arjun. Priya's funded-PhD/family-in-U.S. archetypes and
Rohit's refusal/relative-sponsor/low-English/backlog archetypes select distinct
probe pools.

### Validation gates

`backend/tests/test_question_bank_corpus.py` treats the JSON file as the public
content contract and verifies:

- exactly 120 entries, stable unique IDs, the category distribution above,
  F1/version-1/active metadata, and the complete non-shorthand field set;
- supported trigger syntax and at least two distinct, punctuated follow-ups;
- rubric dimensions, archetype coverage, all five difficulty levels, and
  approved rewritten source families;
- unique, human-readable prompts with no TODO/template markers and at least 50
  entries containing a valid case-field seam; and
- distinct matched pools for the three mandatory mock-profile archetypes plus
  exactly one evidence-triggered financial consistency trap.

## Consequences

- Seed and planner implementations can consume a stable data artifact without
  owning content generation or source interpretation.
- Superadmin edits can version or replace entries later, while v1 remains a
  reproducible baseline for tests and deployed seed evidence.
- Public sources do not become an approval formula. The bank tests credibility,
  consistency, preparation, and delivery; it does not predict a real outcome,
  provide legal advice, or claim that any single answer is determinative.
- New trigger operators, rubric dimensions, categories, or source families
  require an explicit test and content-contract update rather than silently
  appearing in seed data.
