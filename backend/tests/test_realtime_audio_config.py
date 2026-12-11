from __future__ import annotations

import pytest

from backend.app.audio_config import RealismLevel, audio_config_for_realism


def test_clean_realism_disables_glass_and_ambience() -> None:
    config = audio_config_for_realism(RealismLevel.CLEAN)

    assert config.glass.enabled is False
    assert config.ambience.enabled is False


def test_standard_realism_uses_glass_and_low_consulate_bed_without_one_shots() -> None:
    config = audio_config_for_realism(RealismLevel.STANDARD)

    assert config.glass.enabled is True
    assert config.glass.highpass_hz == 300.0
    assert config.glass.lowpass_hz == 3_400.0
    assert config.ambience.enabled is True
    assert config.ambience.profile == "consulate_hall"
    assert config.ambience.level_dbfs == -46.0
    assert config.ambience.events.enabled is False
    assert config.ambience.pre_roll.enabled is True


def test_full_consulate_realism_enables_subtle_one_shots_and_stronger_bed() -> None:
    config = audio_config_for_realism(RealismLevel.FULL_CONSULATE)

    assert config.glass.enabled is True
    assert config.ambience.enabled is True
    assert config.ambience.level_dbfs == -41.0
    assert config.ambience.events.enabled is True
    assert config.ambience.events.frequency == "occasional"
    assert set(config.ambience.events.types) == {"keyboard", "paper", "passport", "stamp"}


def test_realism_level_accepts_persisted_strings_and_rejects_unknown_values() -> None:
    assert audio_config_for_realism("Full Consulate").ambience.events.enabled is True
    assert audio_config_for_realism("full").ambience.events.enabled is True
    assert audio_config_for_realism("standard").ambience.events.enabled is False

    with pytest.raises(ValueError, match="Unsupported realism level"):
        audio_config_for_realism("cinematic")
