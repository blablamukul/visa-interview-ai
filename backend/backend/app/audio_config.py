from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class RealismLevel(StrEnum):
    CLEAN = "clean"
    STANDARD = "standard"
    FULL_CONSULATE = "full_consulate"


@dataclass(frozen=True)
class GlassDspConfig:
    enabled: bool = True
    highpass_hz: float = 300.0
    lowpass_hz: float = 3_400.0
    saturation_drive: float = 1.35
    compression_threshold: float = 0.55
    compression_ratio: float = 3.0
    output_gain_db: float = 1.0
    slapback_delay_ms: float = 14.0
    slapback_gain_db: float = -24.0


@dataclass(frozen=True)
class DuckingConfig:
    enabled: bool = True
    duck_db: float = 4.0


@dataclass(frozen=True)
class AmbienceEventsConfig:
    enabled: bool = False
    frequency: str = "occasional"
    level_dbfs: float = -34.0
    types: tuple[str, ...] = ("keyboard", "paper", "passport", "stamp")
    probe_transition_typing: bool = True


@dataclass(frozen=True)
class PreRollConfig:
    enabled: bool = True
    duration_seconds: float = 5.0
    window_call_delay_seconds: float = 0.15
    window_call_level_dbfs: float = -25.0


@dataclass(frozen=True)
class BackgroundAudioConfig:
    enabled: bool = True
    profile: str = "consulate_hall"
    level_dbfs: float = -46.0
    ducking: DuckingConfig = DuckingConfig()
    events: AmbienceEventsConfig = AmbienceEventsConfig()
    pre_roll: PreRollConfig = PreRollConfig()


@dataclass(frozen=True)
class RealtimeAudioConfig:
    glass: GlassDspConfig
    ambience: BackgroundAudioConfig


def _coerce_realism_level(level: RealismLevel | str) -> RealismLevel:
    if isinstance(level, RealismLevel):
        return level
    normalized = level.strip().lower().replace("-", "_").replace(" ", "_")
    if normalized == "full":
        normalized = RealismLevel.FULL_CONSULATE.value
    try:
        return RealismLevel(normalized)
    except ValueError as exc:
        raise ValueError(f"Unsupported realism level: {level}") from exc


def audio_config_for_realism(level: RealismLevel | str) -> RealtimeAudioConfig:
    level = _coerce_realism_level(level)
    if level is RealismLevel.CLEAN:
        return RealtimeAudioConfig(
            glass=GlassDspConfig(enabled=False),
            ambience=BackgroundAudioConfig(enabled=False, pre_roll=PreRollConfig(enabled=False)),
        )
    if level is RealismLevel.FULL_CONSULATE:
        return RealtimeAudioConfig(
            glass=GlassDspConfig(),
            ambience=BackgroundAudioConfig(
                level_dbfs=-41.0,
                events=AmbienceEventsConfig(enabled=True),
            ),
        )
    return RealtimeAudioConfig(glass=GlassDspConfig(), ambience=BackgroundAudioConfig())
