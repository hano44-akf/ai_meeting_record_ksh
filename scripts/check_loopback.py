"""Record a short generated tone via the default WASAPI loopback device."""

import array
import math
import tempfile
import time
import wave
import winsound
from pathlib import Path

import numpy as np
import pyaudiowpatch as pa

from meeting_recorder.audio import Recorder
from meeting_recorder.storage import create, export


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        tone = root / "tone.wav"
        rate = 48000
        samples = array.array(
            "h",
            (
                int(2500 * math.sin(2 * math.pi * 440 * t / rate))
                for t in range(2 * rate)
            ),
        )
        with wave.open(str(tone), "wb") as wav:
            wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            wav.writeframes(samples.tobytes())
        with pa.PyAudio() as p:
            name = p.get_default_wasapi_loopback()["name"]
        folder = create(root, False)
        events = []
        recorder = Recorder(
            folder, {"output": name}, lambda kind, value: events.append((kind, value))
        )
        recorder.thread.start()
        try:
            deadline = time.monotonic() + 4
            while (
                not any(kind == "started" for kind, _ in events)
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            winsound.PlaySound(str(tone), winsound.SND_FILENAME)
            recorder.commands.put("pause")
            time.sleep(0.4)
            recorder.commands.put("resume")
            time.sleep(0.4)
            winsound.PlaySound(str(tone), winsound.SND_FILENAME)
        finally:
            recorder.commands.put("stop")
            recorder.thread.join(12)
        assert not recorder.thread.is_alive()
        assert not [v for kind, v in events if kind == "error"], events
        assert any(kind == "paused" for kind, _ in events)
        (wav_path,) = export(folder, "wav")
        with wave.open(str(wav_path), "rb") as wav:
            data = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
            nonzero = int(np.count_nonzero(np.abs(data.astype("int32")) > 50))
            assert nonzero > 1000, nonzero
            print(
                f"WASAPI loopback OK: {wav.getframerate()} Hz, {wav.getnchannels()} channels, "
                f"{wav.getnframes()} frames, {nonzero} signal samples"
            )


if __name__ == "__main__":
    main()
