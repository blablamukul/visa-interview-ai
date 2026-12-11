from __future__ import annotations

import json
from pathlib import Path

CORPUS_PATH = Path(__file__).resolve().parents[1] / "backend" / "data" / "personas_f1_v1.json"

PERSONA_FIELDS = {
    "id",
    "version",
    "display_name",
    "temperament",
    "patience_label",
    "patience_ms",
    "want_grace_ms",
    "interruption_style",
    "pace",
    "prompt_fragment",
    "provider_voices",
    "default_realism",
    "active",
}

PROVIDER_VOICE_KEYS = {
    "gemini-3.1-flash-live-preview",
    "gpt-realtime-2.1",
    "gpt-realtime-2.1-mini",
    "gpt-realtime-2",
}


def _load_corpus() -> dict[str, object]:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


def _personas_by_id() -> dict[str, dict[str, object]]:
    corpus = _load_corpus()
    return {persona["id"]: persona for persona in corpus["personas"]}


def test_f1_persona_corpus_has_exact_launch_set_and_defaults() -> None:
    corpus = _load_corpus()
    personas = _personas_by_id()

    assert set(corpus) == {"schema_version", "visa_type", "defaults", "personas"}
    assert corpus["schema_version"] == 1
    assert corpus["visa_type"] == "F1"
    assert corpus["defaults"] == {
        "persona_id": "neutral",
        "realism_level": "standard",
    }
    assert set(personas) == {"strict", "neutral", "warm_probing"}
    assert [persona["display_name"] for persona in corpus["personas"]] == [
        "Strict",
        "Neutral",
        "Warm-but-probing",
    ]
    assert all(set(persona) == PERSONA_FIELDS for persona in personas.values())
    assert all(persona["version"] == 1 for persona in personas.values())
    assert all(persona["active"] is True for persona in personas.values())
    assert all(persona["default_realism"] == "standard" for persona in personas.values())


def test_persona_patience_style_and_pace_match_prd_contract() -> None:
    personas = _personas_by_id()

    assert 10_000 <= personas["strict"]["patience_ms"] <= 12_000
    assert personas["strict"]["patience_label"] == "Low"
    assert personas["strict"]["interruption_style"] == "terse direct re-ask"
    assert personas["strict"]["pace"] == "fast"

    assert personas["neutral"]["patience_ms"] == 18_000
    assert personas["neutral"]["patience_label"] == "Medium"
    assert personas["neutral"]["interruption_style"] == "curt professional re-ask"
    assert personas["neutral"]["pace"] == "medium"

    assert personas["warm_probing"]["patience_ms"] == 25_000
    assert personas["warm_probing"]["patience_label"] == "High"
    assert personas["warm_probing"]["interruption_style"] == "courteous direct re-ask"
    assert personas["warm_probing"]["pace"] == "measured"

    assert (
        personas["strict"]["want_grace_ms"]
        < personas["neutral"]["want_grace_ms"]
        < personas["warm_probing"]["want_grace_ms"]
    )


def test_every_persona_maps_gemini_and_exact_azure_deployments_to_voices() -> None:
    for persona in _personas_by_id().values():
        voices = persona["provider_voices"]
        assert set(voices) == PROVIDER_VOICE_KEYS
        assert all(isinstance(voice, str) and voice for voice in voices.values())
        azure_voices = {
            voices["gpt-realtime-2.1"],
            voices["gpt-realtime-2.1-mini"],
            voices["gpt-realtime-2"],
        }
        assert len(azure_voices) == 1


def test_every_prompt_fragment_enforces_the_session_character_rules() -> None:
    required_rules = (
        "visa interview simulation",
        "stay in character",
        "one or two",
        "never coach",
        "give feedback",
        "encourage the applicant",
        "speak a verdict",
        "never claim real government authority",
        "i ask the questions here",
        "continue with the interview",
    )

    for persona in _personas_by_id().values():
        prompt = persona["prompt_fragment"]
        normalized = prompt.casefold()
        assert all(rule in normalized for rule in required_rules)
        assert "!" not in prompt
        assert len(prompt) <= 500
