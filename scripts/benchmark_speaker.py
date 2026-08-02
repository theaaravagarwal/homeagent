"""Benchmark the optional reviewed speaker encoder without printing biometric data."""

import argparse
import asyncio
import json
import resource
import time
from pathlib import Path

from household_agent.voice.interfaces import AudioSample
from household_agent.voice.service import SpeechBrainSpeakerEncoder


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path, help="local uncompressed signed-16-bit PCM WAV")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--cache-directory", type=Path)
    arguments = parser.parse_args()
    if not 1 <= arguments.runs <= 20:
        parser.error("--runs must be between 1 and 20")

    audio = AudioSample.from_wav(arguments.wav)
    encoder = SpeechBrainSpeakerEncoder(cache_directory=arguments.cache_directory)
    timings: list[float] = []
    dimensions = 0
    unit_norm = 0.0
    for _ in range(arguments.runs):
        started = time.perf_counter()
        embedding = await encoder.encode(audio)
        timings.append(time.perf_counter() - started)
        dimensions = len(embedding)
        unit_norm = sum(value * value for value in embedding)

    print(
        json.dumps(
            {
                "provider": encoder.name,
                "runs": arguments.runs,
                "audio_duration_seconds": round(audio.duration_seconds, 3),
                "embedding_dimensions": dimensions,
                "unit_norm": round(unit_norm, 6),
                "first_inference_seconds": round(timings[0], 3),
                "warm_inference_seconds": [round(value, 3) for value in timings[1:]],
                "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
                "health": await encoder.health(),
                "privacy": "no audio, path, or embedding values are included",
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
