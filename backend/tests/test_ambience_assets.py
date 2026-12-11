from __future__ import annotations

from backend.app.realtime import ambience_assets


def test_consulate_assets_preload_as_mono_pcm16_at_24khz() -> None:
    ambience_assets.clear_cache()
    ambience_assets.preload(sample_rates=(24_000,))

    bed = ambience_assets.load_bed("consulate_hall", 24_000)
    assert len(bed.pcm) >= 30 * 24_000 * 2
    assert bed.rms_dbfs == ambience_assets.BED_REFERENCE_DBFS

    for asset_name in (
        "keyboard",
        "paper_shuffle",
        "passport_counter",
        "stamp_thunk",
        "window_call",
    ):
        variants = ambience_assets.load_event_variants(asset_name, 24_000)
        assert variants
        assert all(variant.pcm for variant in variants)
