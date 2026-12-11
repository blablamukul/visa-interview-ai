from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from backend.app.planner.schemas import InterviewPlan, ProbeArea


@dataclass(frozen=True, slots=True)
class PlanTransition:
    previous_area: str
    current_area: str | None
    typing_cue: bool


@dataclass(frozen=True, slots=True)
class TrapAnswerRecord:
    trap_id: str
    phase: Literal["setup", "probe"]
    answer: str


@dataclass(frozen=True, slots=True)
class RuntimePlanState:
    plan_id: str
    probe_index: int
    probe_area: str | None
    question_index: int
    asked_questions: tuple[str, ...]
    trap_answers: tuple[TrapAnswerRecord, ...]
    complete: bool


class RuntimePlanTracker:
    """Mutable per-session cursor over one immutable interview plan."""

    def __init__(self, plan: InterviewPlan) -> None:
        self.plan = plan
        self._probe_index = 0
        self._question_index = 0
        self._asked_questions: list[str] = []
        self._trap_answers: list[TrapAnswerRecord] = []

    @property
    def is_complete(self) -> bool:
        return self._probe_index >= len(self.plan.probe_areas)

    @property
    def current_probe(self) -> ProbeArea:
        if self.is_complete:
            raise RuntimeError("interview plan has no remaining probe area")
        return self.plan.probe_areas[self._probe_index]

    @property
    def current_wants(self) -> tuple[str, ...]:
        return () if self.is_complete else self.current_probe.wants

    @property
    def next_planned_question(self) -> str | None:
        if self.is_complete or self._question_index >= len(self.current_probe.questions):
            return None
        return self.current_probe.questions[self._question_index]

    @property
    def question_context(self) -> str:
        return self.next_planned_question or (
            self._asked_questions[-1] if self._asked_questions else self.plan.opening
        )

    def mark_question_asked(self, question: str | None = None) -> str:
        selected = (question or self.next_planned_question or "").strip()
        if not selected:
            raise RuntimeError("current probe has no unasked planned question")
        self._asked_questions.append(selected)
        if selected == self.next_planned_question:
            self._question_index += 1
        return selected

    def advance_probe(self) -> PlanTransition:
        previous = self.current_probe.area
        self._probe_index += 1
        self._question_index = 0
        current = None if self.is_complete else self.current_probe.area
        return PlanTransition(
            previous_area=previous,
            current_area=current,
            typing_cue=current is not None and current != previous,
        )

    def record_trap_answer(
        self,
        trap_id: str,
        *,
        phase: Literal["setup", "probe"],
        answer: str,
    ) -> TrapAnswerRecord:
        if trap_id not in {trap.id for trap in self.plan.traps}:
            raise KeyError(f"unknown plan trap: {trap_id}")
        normalized_answer = answer.strip()
        if not normalized_answer:
            raise ValueError("trap answer must not be empty")
        record = TrapAnswerRecord(
            trap_id=trap_id,
            phase=phase,
            answer=normalized_answer,
        )
        self._trap_answers.append(record)
        return record

    def snapshot(self) -> RuntimePlanState:
        return RuntimePlanState(
            plan_id=self.plan.plan_id,
            probe_index=self._probe_index,
            probe_area=None if self.is_complete else self.current_probe.area,
            question_index=self._question_index,
            asked_questions=tuple(self._asked_questions),
            trap_answers=tuple(self._trap_answers),
            complete=self.is_complete,
        )
