"""Provider-neutral officer interruption policy for continuous applicant speech."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass

_WORD_RE = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)?", re.IGNORECASE)
_NUMERIC_SIGNAL_RE = re.compile(
    r"(?:\d|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|lakh|crore|million|"
    r"rupee|dollar)",
    re.IGNORECASE,
)
_UNCERTAIN_CASE_CLAIM_RE = re.compile(
    r"\b(?:not|no|unsure|uncertain|maybe|perhaps|approximately|roughly|around|about)\b|"
    r"\b(?:do not|don't|cannot|can't|could not|couldn't)\s+"
    r"(?:know|recall|remember|confirm)\b|"
    r"\b(?:i\s+)?(?:think|believe|guess)\b",
    re.IGNORECASE,
)
_WANT_MODIFIER_TOKENS = {
    "clear",
    "clearly",
    "complete",
    "detailed",
    "details",
    "exact",
    "exactly",
    "full",
    "precise",
    "precisely",
    "specific",
    "specifically",
}
_WANT_TOKEN_ALIASES = {
    "covered": "cover",
    "covering": "cover",
    "coverage": "cover",
    "covers": "cover",
}
_NUMBER_WORD_VALUES = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}


@dataclass(frozen=True, slots=True)
class InterruptionPolicy:
    patience_ms: int
    want_grace_ms: int = 9_000
    style: str = "curt re-ask"
    drift_word_threshold: int = 90
    drift_unique_ratio: float = 0.34

    def __post_init__(self) -> None:
        if self.patience_ms < 1_000:
            raise ValueError("interruption patience must be at least one second")
        if not 0 < self.want_grace_ms <= self.patience_ms:
            raise ValueError("want grace must be positive and no greater than patience")
        if self.drift_word_threshold < 20:
            raise ValueError("drift word threshold must be at least 20")
        if not 0 < self.drift_unique_ratio <= 1:
            raise ValueError("drift unique ratio must be between zero and one")

    @classmethod
    def strict(cls) -> InterruptionPolicy:
        return cls(patience_ms=10_000, want_grace_ms=7_000, style="terse direct re-ask")

    @classmethod
    def neutral(cls) -> InterruptionPolicy:
        return cls(patience_ms=18_000, want_grace_ms=9_000, style="curt re-ask")

    @classmethod
    def warm(cls) -> InterruptionPolicy:
        return cls(patience_ms=25_000, want_grace_ms=12_000, style="courteous direct re-ask")


@dataclass(frozen=True, slots=True)
class InterruptionDecision:
    reason: str
    question_context: str
    user_speech_duration_ms: int
    instruction: str
    required_want: str | None = None
    answer_excerpt: str | None = None

    def event_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "reason": self.reason,
            "question_context": self.question_context,
            "previous_question": self.question_context,
            "user_speech_duration_ms": self.user_speech_duration_ms,
            "required_want": self.required_want,
            "instruction": self.instruction,
            "contextual_reaction_required": True,
            "verbatim_reask_forbidden": True,
        }
        if self.answer_excerpt:
            payload["answer_excerpt"] = self.answer_excerpt
            payload["answer_excerpt_sha256"] = hashlib.sha256(
                self.answer_excerpt.encode("utf-8")
            ).hexdigest()
        return payload


@dataclass(frozen=True, slots=True)
class CaseClaim:
    provenance: str
    display_value: str
    normalized_amount: int
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class CaseContradictionDecision:
    trap_id: str
    phase: str
    answer: str
    answered_claim: CaseClaim
    conflicting_claims: tuple[CaseClaim, ...]
    instruction: str

    def event_payload(self) -> dict[str, object]:
        return {
            "reason": "high_confidence_case_contradiction",
            "trap_id": self.trap_id,
            "phase": self.phase,
            "answer": self.answer,
            "answered_amount": self.answered_claim.normalized_amount,
            "answered_claim": {
                "provenance": self.answered_claim.provenance,
                "display_value": self.answered_claim.display_value,
                "normalized_amount": self.answered_claim.normalized_amount,
                "currency": self.answered_claim.currency,
            },
            "conflicting_amounts": sorted(
                claim.normalized_amount for claim in self.conflicting_claims
            ),
            "conflicting_claims": [
                {
                    "provenance": claim.provenance,
                    "display_value": claim.display_value,
                    "normalized_amount": claim.normalized_amount,
                    "currency": claim.currency,
                }
                for claim in self.conflicting_claims
            ],
            "instruction": self.instruction,
        }


class CaseContradictionEngine:
    """Detect only explicit numeric contradictions backed by persisted trap claims."""

    def __init__(self, *, maximum_short_answer_words: int = 36) -> None:
        if maximum_short_answer_words < 4:
            raise ValueError("short-answer word limit must be at least four")
        self.maximum_short_answer_words = maximum_short_answer_words

    def evaluate_completed_answer(
        self,
        *,
        transcript: str,
        trap_id: str,
        phase: str,
        claim_values: Sequence[CaseClaim],
    ) -> CaseContradictionDecision | None:
        answer = transcript.strip()
        if phase != "setup" or not answer:
            return None
        if len(_WORD_RE.findall(answer)) > self.maximum_short_answer_words:
            return None
        if _UNCERTAIN_CASE_CLAIM_RE.search(answer):
            return None

        claims_by_amount = {
            claim.normalized_amount: claim
            for claim in claim_values
            if claim.normalized_amount >= 0 and claim.display_value.strip()
        }
        if len(claims_by_amount) < 2:
            return None
        answer_amounts = _extract_case_amounts(answer)
        matched_amounts = answer_amounts & claims_by_amount.keys()
        if len(matched_amounts) != 1:
            return None
        answered_amount = next(iter(matched_amounts))
        answered_claim = claims_by_amount[answered_amount]
        conflicting_claims = tuple(
            claim for amount, claim in sorted(claims_by_amount.items()) if amount != answered_amount
        )
        conflict_summary = ", ".join(claim.display_value for claim in conflicting_claims)
        instruction = (
            "Challenge this case-file contradiction immediately. Be sharp and professional, "
            "not intimidating. State that the case file also contains "
            f"{conflict_summary}, while the applicant just said "
            f"{answered_claim.display_value}. Ask which amount is correct and why they differ. "
            "Use one short question and do not move to another topic."
        )
        return CaseContradictionDecision(
            trap_id=trap_id,
            phase=phase,
            answer=answer,
            answered_claim=answered_claim,
            conflicting_claims=conflicting_claims,
            instruction=instruction,
        )

    @staticmethod
    def looks_like_delivered_challenge(
        transcript: str,
        decision: CaseContradictionDecision,
    ) -> bool:
        expected_amounts = {
            decision.answered_claim.normalized_amount,
            *(claim.normalized_amount for claim in decision.conflicting_claims),
        }
        if not expected_amounts <= _extract_case_amounts(transcript):
            return False
        normalized = transcript.casefold()
        challenge_terms = {
            "which",
            "correct",
            "why",
            "different",
            "differ",
            "changed",
            "reconcile",
            "explain",
        }
        return "?" in transcript or bool(challenge_terms & set(_WORD_RE.findall(normalized)))


class OfficerInterruptionEngine:
    """Evaluate interruption triggers once per active applicant turn."""

    def __init__(self, policy: InterruptionPolicy) -> None:
        self.policy = policy
        self._question_context = "current question"
        self._required_want: str | None = None
        self._allow_transcriptless_want = True
        self._triggered = False

    def begin_turn(
        self,
        *,
        question_context: str,
        required_want: str | None = None,
        allow_transcriptless_want: bool = True,
    ) -> None:
        self._question_context = question_context.strip() or "current question"
        self._required_want = required_want.strip() if required_want else None
        self._allow_transcriptless_want = allow_transcriptless_want
        self._triggered = False

    def evaluate(
        self,
        *,
        active_speech_ms: int,
        transcript: str,
    ) -> InterruptionDecision | None:
        if self._triggered or active_speech_ms < 0:
            return None

        if active_speech_ms < self.policy.patience_ms:
            return None

        reason: str
        required_want = self._required_want
        transcript_text = transcript.strip()
        if (
            required_want
            and transcript_text
            and not self._satisfies_want(transcript, required_want)
        ):
            reason = "missing_plan_want"
        elif self._looks_drifted(transcript):
            reason = "answer_drift"
        else:
            reason = "patience_budget"
        self._triggered = True
        applicant_excerpt = " ".join(transcript_text.split())[-600:]
        previous_question = self._question_context
        if reason == "missing_plan_want" and required_want:
            instruction = (
                "Interrupt now. React to one concrete phrase in the applicant's actual words, "
                "then ask one narrower "
                f"follow-up that obtains: {required_want}. Do not repeat the previous question "
                "verbatim or restart it. "
                f"Previous question (context only): {previous_question}. "
                f"Applicant words: {applicant_excerpt or '[use the live input turn]'}"
            )
        elif reason == "answer_drift":
            instruction = (
                "Interrupt now. Refer to the applicant's actual drift in a few words and redirect "
                "with one narrower follow-up. Do not repeat the previous question verbatim or "
                "restart it. "
                f"Previous question (context only): {previous_question}. "
                f"Applicant words: {applicant_excerpt or '[use the live input turn]'}"
            )
        elif required_want:
            instruction = (
                "Interrupt now. Acknowledge that the applicant was still answering, then ask one "
                f"shorter contextual follow-up that obtains: {required_want}. React to one "
                "concrete phrase from the live input. Do not repeat the previous question verbatim "
                "or restart it. "
                f"Previous question (context only): {previous_question}. "
                f"Applicant words: {applicant_excerpt or '[use the live input turn]'}"
            )
        else:
            instruction = (
                "Interrupt now. React to one concrete phrase from the long answer and ask one "
                "shorter, contextual follow-up. Do not repeat the previous question verbatim or "
                "restart it. "
                f"Previous question (context only): {previous_question}. "
                f"Applicant words: {applicant_excerpt or '[use the live input turn]'}"
            )
        return InterruptionDecision(
            reason=reason,
            question_context=self._question_context,
            user_speech_duration_ms=active_speech_ms,
            instruction=instruction,
            required_want=required_want,
            answer_excerpt=applicant_excerpt or None,
        )

    @staticmethod
    def _satisfies_want(transcript: str, required_want: str) -> bool:
        wanted_tokens = _normalized_want_tokens(required_want, ignore_modifiers=True)
        if wanted_tokens & {"amount", "number", "cost", "income"}:
            return _NUMERIC_SIGNAL_RE.search(transcript) is not None
        if not wanted_tokens:
            return bool(transcript.strip())
        transcript_tokens = _normalized_want_tokens(transcript)
        return len(wanted_tokens & transcript_tokens) / len(wanted_tokens) >= 0.5

    def _looks_drifted(self, transcript: str) -> bool:
        words = [word.lower() for word in _WORD_RE.findall(transcript)]
        if len(words) < self.policy.drift_word_threshold:
            return False
        unique_ratio = len(set(words)) / len(words)
        return unique_ratio <= self.policy.drift_unique_ratio


def _normalized_want_tokens(value: str, *, ignore_modifiers: bool = False) -> set[str]:
    tokens: set[str] = set()
    for raw_token in _WORD_RE.findall(value.casefold()):
        token = _WANT_TOKEN_ALIASES.get(raw_token, raw_token)
        if ignore_modifiers and token in _WANT_MODIFIER_TOKENS:
            continue
        if len(token) >= 4:
            tokens.add(token)
    return tokens


def _extract_case_amounts(value: str) -> set[int]:
    normalized = value.casefold().replace("₹", " inr ")
    amounts: set[int] = set()
    for match in re.finditer(
        r"(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>crores?|lakhs?|lacs?|l)\b",
        normalized,
    ):
        multiplier = 10_000_000 if match.group("unit").startswith("crore") else 100_000
        amounts.add(round(float(match.group("number")) * multiplier))
    word_pattern = "|".join(sorted(_NUMBER_WORD_VALUES, key=len, reverse=True))
    for match in re.finditer(
        rf"(?P<number>{word_pattern})(?:[-\s]+(?P<ones>one|two|three|four|five|six|seven|eight|nine))?\s+"
        r"(?P<unit>crores?|lakhs?|lacs?)\b",
        normalized,
    ):
        number = _NUMBER_WORD_VALUES[match.group("number")]
        if match.group("ones") and number >= 20:
            number += _NUMBER_WORD_VALUES[match.group("ones")]
        multiplier = 10_000_000 if match.group("unit").startswith("crore") else 100_000
        amounts.add(number * multiplier)
    for match in re.finditer(r"(?<!\d)(?P<number>\d[\d,]{5,})(?!\d)", normalized):
        digits = match.group("number").replace(",", "")
        if digits.isdigit():
            amounts.add(int(digits))
    return amounts
