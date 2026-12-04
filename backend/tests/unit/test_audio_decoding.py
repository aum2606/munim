"""Voice notes must be readable by the installed audio libraries. Tests fake the speech model, so
without this a library upgrade can break every voice note unnoticed (PyAV 19 did)."""

import io
import math
import struct
import wave

from faster_whisper.audio import decode_audio  # decoding only: no speech model is loaded


def test_the_installed_libraries_can_decode_audio() -> None:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        tone = [int(8000 * math.sin(2 * math.pi * 440 * n / 8000)) for n in range(8000)]
        out.writeframes(struct.pack(f"<{len(tone)}h", *tone))
    buffer.seek(0)

    samples = decode_audio(buffer, sampling_rate=16000)

    assert 15_000 < len(samples) < 17_000  # one second, resampled to 16 kHz
    assert float(abs(samples).max()) > 0.1  # the tone survived, not silence
