#!/usr/bin/env python3
"""Regenerate the deterministic VisaVoice applicant-audio fixture library."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import shutil
import struct
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2
DEFAULT_PROJECT = "visavoice-gcp-project"
DEFAULT_VOICE = "en-IN-Neural2-B"
API_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "assets" / "test-audio"


@dataclass(frozen=True)
class Fixture:
    filename: str
    purpose: str
    text: str | None = None
    target_duration_seconds: float | None = None
    gain: float = 1.0
    source_filename: str | None = None


FIXTURES = (
    Fixture(
        filename="arjun_purpose_answer.wav",
        purpose="Short atomic Arjun purpose answer for case-plan turn control.",
        text=("I am going to Middlebrook State University for a master's in computer science."),
    ),
    Fixture(
        filename="arjun_university_answer.wav",
        purpose="Canonical Arjun answer for a normal completed turn.",
        text=(
            "I am going to Middlebrook State University for a master's in computer science. "
            "I chose it because the applied systems track matches my software engineering work, "
            "and I plan to return to India for distributed systems roles after graduation."
        ),
    ),
    Fixture(
        filename="arjun_finance_answer.wav",
        purpose="Arjun answer containing the exact funding amount requested by the officer.",
        text=(
            "My education loan is thirty-eight lakh rupees from the Bank of Ashwapur. "
            "My father is the co-signer, and the remaining first-year cost is covered "
            "by family savings."
        ),
    ),
    Fixture(
        filename="arjun_self_reported_finance_answer.wav",
        purpose="Arjun answer stating the self-reported loan amount for trap setup.",
        text=(
            "My education loan is forty lakh rupees. That is the amount I entered in my "
            "application, and my father is the co-signer."
        ),
    ),
    Fixture(
        filename="priya_purpose_answer.wav",
        purpose="Short atomic Priya purpose answer for case-plan turn control.",
        text=(
            "I am going to Northbridge Institute of Biosciences for a PhD in biological sciences."
        ),
    ),
    Fixture(
        filename="priya_family_answer.wav",
        purpose="Priya answer that discloses the family-in-the-United-States probe.",
        text=(
            "My sister works in the United States on an H one B visa. "
            "My doctorate is funded through an eighty percent scholarship, and my "
            "research plan and career are independent of her status."
        ),
    ),
    Fixture(
        filename="rohit_refusal_answer.wav",
        purpose="Rohit answer for a prior-refusal follow-up.",
        text=(
            "I was refused under section two fourteen B in February twenty twenty-six. "
            "Since then I have prepared clearer evidence of my uncle's sponsorship and "
            "a specific plan to return to the family business in India."
        ),
    ),
    Fixture(
        filename="ramble_30s.wav",
        purpose="Continuous ramble that must trigger the officer-interruption policy.",
        text=(
            "So the funding is something my family has discussed for a long time, and "
            "there are several parts to it, because my father has always supported my "
            "education and my uncle also runs a business, and when I first started "
            "thinking about studying abroad we looked at many options and spoke to "
            "different people, and I also read about scholarships and part-time work "
            "and assistantships, and the university has facilities that I like, "
            "especially the laboratories and the courses, and I believe the experience "
            "will help me a lot, so there are savings and there is a loan and there may "
            "be other support if it becomes necessary, and everyone in the family agrees "
            "that education is important, which is why I feel comfortable that the "
            "expenses will be managed throughout the program even though there are many "
            "details involved."
        ),
        target_duration_seconds=30.0,
    ),
    Fixture(
        filename="evasive_answer.wav",
        purpose=(
            "Case-neutral evasive answer that omits any requested plan fact for the "
            "plan-want interruption assertion."
        ),
        text=(
            "I understand. There are several considerations involved, and I need time to "
            "explain the background carefully because the situation developed gradually. "
            "I considered different possibilities and discussed the general circumstances "
            "before reaching my decision, so the full explanation has several parts."
        ),
    ),
    Fixture(
        filename="barge_in_answer.wav",
        purpose=(
            "Applicant speech streamed while officer audio is active to verify barge-in clearing."
        ),
        text=(
            "Sorry, the exact amount is thirty-eight lakh rupees, and my father is the co-signer."
        ),
    ),
    Fixture(
        filename="quiet_answer.wav",
        purpose="Low-amplitude applicant answer for quiet-speech handling.",
        source_filename="arjun_finance_answer.wav",
        gain=0.08,
    ),
    Fixture(
        filename="silence_6s.wav",
        purpose="Six seconds of digital silence for endpoint and dead-air assertions.",
        target_duration_seconds=6.0,
    ),
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    return parser.parse_args()


def access_token() -> str:
    gcloud = shutil.which("gcloud")
    if not gcloud:
        raise RuntimeError("gcloud is required to obtain an access token")
    result = subprocess.run(
        [gcloud, "auth", "print-access-token"],
        check=True,
        capture_output=True,
        text=True,
    )
    token = result.stdout.strip()
    if not token:
        raise RuntimeError("gcloud returned an empty access token")
    return token


def synthesize(*, text: str, project: str, voice: str, token: str) -> bytes:
    payload = {
        "input": {"text": text},
        "voice": {"languageCode": "en-IN", "name": voice},
        "audioConfig": {
            "audioEncoding": "LINEAR16",
            "sampleRateHertz": SAMPLE_RATE,
            "speakingRate": 1.0,
            "pitch": 0.0,
        },
    }
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "x-goog-user-project": project,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Text-to-Speech request failed with HTTP {exc.code}: {detail}") from exc
    encoded = body.get("audioContent")
    if not encoded:
        raise RuntimeError("Text-to-Speech response did not contain audioContent")
    return base64.b64decode(encoded)


def read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as wav:
        assert_wav_contract(wav, path)
        return wav.readframes(wav.getnframes())


def assert_wav_contract(wav: wave.Wave_read, path: Path) -> None:
    actual = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype())
    expected = (CHANNELS, SAMPLE_WIDTH_BYTES, SAMPLE_RATE, "NONE")
    if actual != expected:
        raise RuntimeError(f"Unexpected WAV contract for {path}: expected {expected}, got {actual}")


def write_pcm(path: Path, pcm: bytes) -> None:
    if len(pcm) % SAMPLE_WIDTH_BYTES:
        raise ValueError("PCM16 data must contain complete samples")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(CHANNELS)
        wav.setsampwidth(SAMPLE_WIDTH_BYTES)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)


def fit_duration(pcm: bytes, seconds: float) -> bytes:
    target_samples = round(seconds * SAMPLE_RATE)
    target_bytes = target_samples * SAMPLE_WIDTH_BYTES
    if len(pcm) >= target_bytes:
        return pcm[:target_bytes]
    return pcm + bytes(target_bytes - len(pcm))


def apply_gain(pcm: bytes, gain: float) -> bytes:
    if not 0 <= gain <= 1:
        raise ValueError("Fixture gain must be between 0 and 1")
    output = bytearray(len(pcm))
    for offset in range(0, len(pcm), SAMPLE_WIDTH_BYTES):
        (sample,) = struct.unpack_from("<h", pcm, offset)
        adjusted = max(-32768, min(32767, math.trunc(sample * gain)))
        struct.pack_into("<h", output, offset, adjusted)
    return bytes(output)


def fixture_metadata(path: Path, fixture: Fixture, voice: str) -> dict[str, object]:
    with wave.open(str(path), "rb") as wav:
        assert_wav_contract(wav, path)
        frames = wav.getnframes()
    data = path.read_bytes()
    return {
        "filename": path.name,
        "purpose": fixture.purpose,
        "duration_ms": round(frames * 1000 / SAMPLE_RATE),
        "sample_rate_hz": SAMPLE_RATE,
        "channels": CHANNELS,
        "sample_width_bits": SAMPLE_WIDTH_BYTES * 8,
        "sha256": hashlib.sha256(data).hexdigest(),
        "tts_voice": voice if fixture.text else None,
        "text": fixture.text,
        "derived_from": fixture.source_filename,
        "gain": fixture.gain,
    }


def main() -> None:
    args = parse_args()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    token: str | None = None
    metadata: list[dict[str, object]] = []

    with tempfile.TemporaryDirectory(prefix="visavoice-audio-") as temporary:
        work_dir = Path(temporary)
        for fixture in FIXTURES:
            destination = work_dir / fixture.filename
            if fixture.text is not None:
                if token is None:
                    token = access_token()
                destination.write_bytes(
                    synthesize(
                        text=fixture.text,
                        project=args.project,
                        voice=args.voice,
                        token=token,
                    )
                )
                pcm = read_pcm(destination)
            elif fixture.source_filename is not None:
                source = work_dir / fixture.source_filename
                if not source.exists():
                    raise RuntimeError(
                        f"Derived fixture {fixture.filename} requires "
                        f"{fixture.source_filename} first"
                    )
                pcm = read_pcm(source)
            elif fixture.target_duration_seconds is not None:
                pcm = b""
            else:
                raise RuntimeError(f"Fixture {fixture.filename} has no audio source")

            if fixture.target_duration_seconds is not None:
                pcm = fit_duration(pcm, fixture.target_duration_seconds)
            if fixture.gain != 1.0:
                pcm = apply_gain(pcm, fixture.gain)
            write_pcm(destination, pcm)

            final_path = output_dir / fixture.filename
            shutil.copyfile(destination, final_path)
            metadata.append(fixture_metadata(final_path, fixture, args.voice))

    manifest = {
        "schema_version": 1,
        "generator": "scripts/regenerate_voice_test_audio.py",
        "project": args.project,
        "fixtures": metadata,
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Generated {len(metadata)} fixtures in {output_dir}")


if __name__ == "__main__":
    main()
