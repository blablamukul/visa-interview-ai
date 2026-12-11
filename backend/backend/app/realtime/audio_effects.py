"""Server-side consulate ambience rendering for outbound officer audio."""

from __future__ import annotations

import audioop
import math
import random

from backend.app.audio_config import BackgroundAudioConfig, RealtimeAudioConfig
from backend.app.realtime import ambience_assets
from backend.app.realtime.glass_dsp import GlassWindowDsp

PCM_WIDTH = 2
_DUCK_ATTACK_SECONDS = 0.30
_DUCK_RELEASE_SECONDS = 1.8
_DUCK_HOLD_SECONDS = 0.6
_ENVELOPE_BLOCK_SECONDS = 0.02
_EVENT_GAP_SECONDS = {
    "sparse": (40.0, 110.0),
    "occasional": (18.0, 55.0),
    "lively": (8.0, 28.0),
}


def _gain_factor(gain_db: float) -> float:
    return math.pow(10.0, gain_db / 20.0)


class AmbienceEngine:
    """Render one session's continuous bed on a sample-position clock."""

    def __init__(
        self,
        config: BackgroundAudioConfig,
        *,
        sample_rate: int,
        rng: random.Random | None = None,
    ):
        self._config = config
        self._enabled = config.enabled
        self._sample_rate = sample_rate
        self._rng = rng or random.Random()
        self._position = 0
        self._loop = b""
        self._event_banks: dict[str, tuple[bytes, ...]] = {}
        self._active_event: bytes | None = None
        self._active_event_offset = 0
        self._samples_to_next_event = 0
        self._last_event_choice: tuple[str, int] | None = None
        self._envelope = 0.0 if self._enabled else 1.0
        self._duck_factor = 1.0
        if self._enabled and config.ducking.enabled:
            self._duck_factor = _gain_factor(-config.ducking.duck_db)
        self._silence_run_samples = round(_DUCK_HOLD_SECONDS * sample_rate)

        if not self._enabled:
            return
        bed = ambience_assets.load_bed(config.profile, sample_rate)
        self._loop = audioop.mul(
            bed.pcm,
            PCM_WIDTH,
            _gain_factor(config.level_dbfs - bed.rms_dbfs),
        )
        loop_samples = len(self._loop) // PCM_WIDTH
        if loop_samples:
            self._position = self._rng.randrange(loop_samples) * PCM_WIDTH
        if config.events.enabled:
            for kind in config.events.types:
                asset_name = ambience_assets.EVENT_KIND_ASSETS.get(kind)
                if asset_name is None:
                    continue
                variants = ambience_assets.load_event_variants(asset_name, sample_rate)
                scaled = tuple(
                    audioop.mul(
                        variant.pcm,
                        PCM_WIDTH,
                        _gain_factor(config.events.level_dbfs - variant.peak_dbfs),
                    )
                    for variant in variants
                )
                if scaled:
                    self._event_banks[kind] = scaled
            if self._event_banks:
                self._schedule_next_event()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def continuous(self) -> bool:
        return self._enabled and bool(self._loop)

    def mix_into_speech(self, pcm16_mono: bytes) -> bytes:
        if not self.continuous or len(pcm16_mono) < PCM_WIDTH:
            return pcm16_mono
        even_length = len(pcm16_mono) - len(pcm16_mono) % PCM_WIDTH
        background = self._render(even_length // PCM_WIDTH, under_speech=True)
        mixed = audioop.add(pcm16_mono[:even_length], background, PCM_WIDTH)
        return mixed + pcm16_mono[even_length:]

    def silence_frame(self, sample_count: int) -> bytes | None:
        if not self.continuous or sample_count <= 0:
            return None
        return self._render(sample_count, under_speech=False)

    def render_pre_roll(self) -> bytes | None:
        """Render the configured hall lead-in with its Window 7 PA call."""
        pre_roll = self._config.pre_roll
        if not self.continuous or not pre_roll.enabled:
            return None
        sample_count = round(pre_roll.duration_seconds * self._sample_rate)
        bed = self._render(sample_count, under_speech=False)
        variants = ambience_assets.load_event_variants(
            ambience_assets.PRE_ROLL_WINDOW_CALL_ASSET,
            self._sample_rate,
        )
        if not variants:
            return bed

        event = self._rng.choice(variants)
        event_pcm = audioop.mul(
            event.pcm,
            PCM_WIDTH,
            _gain_factor(pre_roll.window_call_level_dbfs - event.peak_dbfs),
        )
        offset = round(pre_roll.window_call_delay_seconds * self._sample_rate) * PCM_WIDTH
        if offset >= len(bed):
            return bed
        event_pcm = event_pcm[: len(bed) - offset]
        layer = bytearray(len(bed))
        layer[offset : offset + len(event_pcm)] = event_pcm
        return audioop.add(bed, bytes(layer), PCM_WIDTH)

    def trigger_one_shot(self, kind: str) -> bool:
        """Start a configured environmental event on the next rendered frame."""
        variants = self._event_banks.get(kind)
        if not variants:
            return False
        self._active_event = self._rng.choice(variants)
        self._active_event_offset = 0
        return True

    def trigger_probe_transition_typing(self) -> bool:
        """Mask a probe-area transition with a fresh, subtle typing sequence."""
        if not self._config.events.probe_transition_typing:
            return False
        typing = self._event_banks.get("keyboard")
        if not typing:
            return False
        order = list(range(len(typing)))
        self._rng.shuffle(order)
        first = audioop.mul(
            typing[order[0]],
            PCM_WIDTH,
            _gain_factor(self._rng.uniform(-1.5, 1.5)),
        )
        gap = b"\x00" * (PCM_WIDTH * round(self._rng.uniform(0.28, 0.72) * self._sample_rate))
        second = audioop.mul(
            typing[order[1 % len(order)]],
            PCM_WIDTH,
            _gain_factor(self._rng.uniform(-1.5, 1.5)),
        )
        self._active_event = first + gap + second
        self._active_event_offset = 0
        return True

    def _render(self, sample_count: int, *, under_speech: bool) -> bytes:
        block_size = max(1, round(self._sample_rate * _ENVELOPE_BLOCK_SECONDS))
        chunks: list[bytes] = []
        remaining = sample_count
        while remaining:
            current_size = min(block_size, remaining)
            chunk = self._next_loop_slice(current_size * PCM_WIDTH)
            envelope = self._advance_envelope(current_size, under_speech)
            if abs(envelope - 1.0) > 0.001:
                chunk = audioop.mul(chunk, PCM_WIDTH, envelope)
            chunks.append(chunk)
            remaining -= current_size
        rendered = chunks[0] if len(chunks) == 1 else b"".join(chunks)
        event = self._advance_events(sample_count * PCM_WIDTH, under_speech=under_speech)
        if event is not None:
            rendered = audioop.add(rendered, event, PCM_WIDTH)
        return rendered

    def _advance_events(self, byte_count: int, *, under_speech: bool) -> bytes | None:
        if self._active_event is None and self._event_banks:
            self._samples_to_next_event -= byte_count // PCM_WIDTH
            if self._samples_to_next_event <= 0 and not under_speech:
                self._active_event = self._pick_scheduled_event()
                self._active_event_offset = 0
                self._schedule_next_event()
        if self._active_event is None:
            return None
        start = self._active_event_offset
        chunk = self._active_event[start : start + byte_count]
        self._active_event_offset += len(chunk)
        if self._active_event_offset >= len(self._active_event):
            self._active_event = None
            self._active_event_offset = 0
        if len(chunk) < byte_count:
            chunk += b"\x00" * (byte_count - len(chunk))
        return chunk

    def _schedule_next_event(self) -> None:
        low, high = _EVENT_GAP_SECONDS[self._config.events.frequency]
        self._samples_to_next_event = round(self._rng.uniform(low, high) * self._sample_rate)

    def _pick_scheduled_event(self) -> bytes:
        kinds = tuple(self._event_banks)
        for _ in range(2):
            kind = self._rng.choice(kinds)
            variants = self._event_banks[kind]
            variant_index = self._rng.randrange(len(variants))
            if (kind, variant_index) != self._last_event_choice:
                break
        self._last_event_choice = (kind, variant_index)
        return variants[variant_index]

    def _advance_envelope(self, sample_count: int, under_speech: bool) -> float:
        if under_speech:
            self._silence_run_samples = 0
            target = self._duck_factor
        else:
            hold_samples = round(_DUCK_HOLD_SECONDS * self._sample_rate)
            in_hold = self._silence_run_samples < hold_samples
            self._silence_run_samples += sample_count
            target = self._duck_factor if in_hold else 1.0

        if self._envelope == target:
            return target
        time_constant = _DUCK_ATTACK_SECONDS if target < self._envelope else _DUCK_RELEASE_SECONDS
        elapsed = sample_count / self._sample_rate
        alpha = 1.0 - math.exp(-elapsed / time_constant)
        self._envelope += (target - self._envelope) * alpha
        if abs(self._envelope - target) < 0.001:
            self._envelope = target
        return self._envelope

    def _next_loop_slice(self, byte_count: int) -> bytes:
        output = bytearray()
        remaining = byte_count
        while remaining:
            take = min(remaining, len(self._loop) - self._position)
            output.extend(self._loop[self._position : self._position + take])
            self._position = (self._position + take) % len(self._loop)
            remaining -= take
        return bytes(output)


class OfficerAudioPipeline:
    """The sole outbound officer-audio effects interface for provider bridges."""

    def __init__(
        self,
        config: RealtimeAudioConfig,
        *,
        sample_rate: int = 24_000,
        rng: random.Random | None = None,
    ):
        self._glass = GlassWindowDsp(config.glass, sample_rate=sample_rate)
        self._ambience = AmbienceEngine(config.ambience, sample_rate=sample_rate, rng=rng)

    @property
    def continuous_ambience(self) -> bool:
        return self._ambience.continuous

    def process_speech(self, pcm16_mono: bytes) -> bytes:
        glass_audio = self._glass.process(pcm16_mono)
        return self._ambience.mix_into_speech(glass_audio)

    def silence_frame(self, sample_count: int) -> bytes | None:
        return self._ambience.silence_frame(sample_count)

    def render_pre_roll(self) -> bytes | None:
        return self._ambience.render_pre_roll()

    def trigger_one_shot(self, kind: str) -> bool:
        return self._ambience.trigger_one_shot(kind)

    def trigger_probe_transition_typing(self) -> bool:
        return self._ambience.trigger_probe_transition_typing()
