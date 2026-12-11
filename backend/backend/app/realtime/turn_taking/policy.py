"""Configuration for the mandatory local turn-taking stack.

The product never delegates endpointing to a provider. Invalid optional tuning
therefore falls back to these local defaults, not to Gemini or Azure VAD.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Any

TURN_TAKING_MODE_LOCAL = "local"


@dataclass(frozen=True)
class BargeInConfig:
    confirm_ms_while_speaking: int = 360
    confirm_ms_while_silent: int = 96
    voiced_ratio: float = 0.75
    vad_threshold: float = 0.6


@dataclass(frozen=True)
class EndpointConfig:
    base_silence_ms: int = 960
    closed_question_silence_ms: int = 960
    open_question_silence_ms: int = 1216
    min_silence_ms: int = 224
    max_hold_ms: int = 1800
    max_utterance_ms: int = 20_000


@dataclass(frozen=True)
class SmartTurnConfig:
    enabled: bool = True
    complete_threshold: float = 0.7
    retry_silence_ms: int = 416


@dataclass(frozen=True)
class TurnTakingConfig:
    mode: str = TURN_TAKING_MODE_LOCAL
    prefix_ms: int = 256
    barge_in: BargeInConfig = field(default_factory=BargeInConfig)
    endpoint: EndpointConfig = field(default_factory=EndpointConfig)
    smart_turn: SmartTurnConfig = field(default_factory=SmartTurnConfig)
    phase_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def for_phase(self, phase: str | None) -> TurnTakingConfig:
        if not phase:
            return self
        override = self.phase_overrides.get(phase)
        if not isinstance(override, dict) or not override:
            return self
        return _apply_partial(self, override)

    def silence_ms_for_reply_class(self, reply_class: str | None) -> int:
        if reply_class == "closed":
            return self.endpoint.closed_question_silence_ms
        if reply_class == "open":
            return self.endpoint.open_question_silence_ms
        return self.endpoint.base_silence_ms


def _apply_partial(config: TurnTakingConfig, override: dict[str, Any]) -> TurnTakingConfig:
    updates: dict[str, Any] = {}
    if "prefix_ms" in override:
        updates["prefix_ms"] = _coerce_int(
            override["prefix_ms"], field_name="prefix_ms", minimum=0, maximum=1000
        )
    if "barge_in" in override:
        raw = _section(override, "barge_in")
        updates["barge_in"] = BargeInConfig(
            confirm_ms_while_speaking=_coerce_int(
                raw.get("confirm_ms_while_speaking", config.barge_in.confirm_ms_while_speaking),
                field_name="barge_in.confirm_ms_while_speaking",
                minimum=64,
                maximum=2000,
            ),
            confirm_ms_while_silent=_coerce_int(
                raw.get("confirm_ms_while_silent", config.barge_in.confirm_ms_while_silent),
                field_name="barge_in.confirm_ms_while_silent",
                minimum=32,
                maximum=1000,
            ),
            voiced_ratio=_coerce_float(
                raw.get("voiced_ratio", config.barge_in.voiced_ratio),
                field_name="barge_in.voiced_ratio",
                minimum=0.3,
                maximum=1.0,
            ),
            vad_threshold=_coerce_float(
                raw.get("vad_threshold", config.barge_in.vad_threshold),
                field_name="barge_in.vad_threshold",
                minimum=0.1,
                maximum=0.95,
            ),
        )
    if "endpoint" in override:
        raw = _section(override, "endpoint")
        updates["endpoint"] = EndpointConfig(
            base_silence_ms=_coerce_int(
                raw.get("base_silence_ms", config.endpoint.base_silence_ms),
                field_name="endpoint.base_silence_ms",
                minimum=150,
                maximum=3000,
            ),
            closed_question_silence_ms=_coerce_int(
                raw.get(
                    "closed_question_silence_ms",
                    config.endpoint.closed_question_silence_ms,
                ),
                field_name="endpoint.closed_question_silence_ms",
                minimum=150,
                maximum=3000,
            ),
            open_question_silence_ms=_coerce_int(
                raw.get("open_question_silence_ms", config.endpoint.open_question_silence_ms),
                field_name="endpoint.open_question_silence_ms",
                minimum=150,
                maximum=3000,
            ),
            min_silence_ms=_coerce_int(
                raw.get("min_silence_ms", config.endpoint.min_silence_ms),
                field_name="endpoint.min_silence_ms",
                minimum=96,
                maximum=1000,
            ),
            max_hold_ms=_coerce_int(
                raw.get("max_hold_ms", config.endpoint.max_hold_ms),
                field_name="endpoint.max_hold_ms",
                minimum=400,
                maximum=5000,
            ),
            max_utterance_ms=_coerce_int(
                raw.get("max_utterance_ms", config.endpoint.max_utterance_ms),
                field_name="endpoint.max_utterance_ms",
                minimum=5000,
                maximum=120_000,
            ),
        )
    if "smart_turn" in override:
        raw = _section(override, "smart_turn")
        updates["smart_turn"] = SmartTurnConfig(
            enabled=_coerce_bool(
                raw.get("enabled", config.smart_turn.enabled),
                field_name="smart_turn.enabled",
            ),
            complete_threshold=_coerce_float(
                raw.get("complete_threshold", config.smart_turn.complete_threshold),
                field_name="smart_turn.complete_threshold",
                minimum=0.1,
                maximum=0.95,
            ),
            retry_silence_ms=_coerce_int(
                raw.get("retry_silence_ms", config.smart_turn.retry_silence_ms),
                field_name="smart_turn.retry_silence_ms",
                minimum=128,
                maximum=2000,
            ),
        )
    return replace(config, **updates) if updates else config


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw[name]
    if not isinstance(value, dict):
        raise ValueError(f"turn_taking.{name} must be an object")
    return value


def _coerce_int(value: Any, *, field_name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"turn_taking.{field_name} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"turn_taking.{field_name} must be an integer") from exc
    if result < minimum or result > maximum:
        raise ValueError(f"turn_taking.{field_name} must be between {minimum} and {maximum}")
    return result


def _coerce_float(value: Any, *, field_name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        raise ValueError(f"turn_taking.{field_name} must be a number")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"turn_taking.{field_name} must be a number") from exc
    if result < minimum or result > maximum:
        raise ValueError(f"turn_taking.{field_name} must be between {minimum:g} and {maximum:g}")
    return result


def _coerce_bool(value: Any, *, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on", "enabled"}:
            return True
        if normalized in {"0", "false", "no", "off", "disabled"}:
            return False
    raise ValueError(f"turn_taking.{field_name} must be true or false")


def normalize_turn_taking_config(raw: Any) -> TurnTakingConfig:
    if raw is None:
        return TurnTakingConfig()
    if not isinstance(raw, dict):
        raise ValueError("turn_taking must be an object")
    mode = str(raw.get("mode") or TURN_TAKING_MODE_LOCAL).strip().lower()
    if mode != TURN_TAKING_MODE_LOCAL:
        raise ValueError("turn_taking local mode is required")
    config = _apply_partial(TurnTakingConfig(), raw)
    phase_overrides_raw = raw.get("phase_overrides")
    if phase_overrides_raw is None:
        return config
    if not isinstance(phase_overrides_raw, dict):
        raise ValueError("turn_taking.phase_overrides must be an object")
    phase_overrides: dict[str, dict[str, Any]] = {}
    for phase_key, override in phase_overrides_raw.items():
        if not isinstance(override, dict):
            raise ValueError(f"turn_taking.phase_overrides.{phase_key} must be an object")
        _apply_partial(config, override)
        phase_overrides[str(phase_key)] = override
    return replace(config, phase_overrides=phase_overrides)


def turn_taking_config_from_runtime(runtime_config: dict[str, Any] | None) -> TurnTakingConfig:
    """Resolve optional runtime tuning while preserving mandatory local mode.

    Invalid persisted values are treated as a configuration-quality issue, not
    permission to enable provider VAD. The current session uses safe local
    defaults and callers can persist the parse error in their config snapshot.
    """

    raw = runtime_config.get("turn_taking") if isinstance(runtime_config, dict) else None
    try:
        return normalize_turn_taking_config(raw)
    except ValueError:
        return TurnTakingConfig()
