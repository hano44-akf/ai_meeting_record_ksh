"""Collect technical details without reading meeting records."""

import importlib.metadata
import json
import platform
import shutil
import subprocess

from .audio import available


def write(path):
    info = {
        "os": platform.platform(),
        "python": platform.python_version(),
        "cpu": platform.processor(),
    }
    for pkg in ("PySide6-Essentials", "PyAudioWPatch", "faster-whisper", "ctranslate2"):
        info[pkg] = importlib.metadata.version(pkg)
    try:
        info["audio_device_counts"] = {k: len(v) for k, v in available().items()}
    except Exception as exc:
        info["audio_error"] = type(exc).__name__
    if smi := shutil.which("nvidia-smi"):
        try:
            info["gpu"] = (
                subprocess.check_output(
                    [
                        smi,
                        "--query-gpu=name,driver_version,memory.total,memory.free",
                        "--format=csv,noheader",
                    ],
                    text=True,
                    timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                .strip()
                .splitlines()
            )
        except (OSError, subprocess.SubprocessError) as exc:
            info["gpu_error"] = type(exc).__name__
    try:
        import numpy as np
        from faster_whisper.vad import get_speech_timestamps

        info["local_vad_smoke"] = not get_speech_timestamps(
            np.zeros(16000, dtype=np.float32)
        )
    except Exception as exc:
        info["local_vad_error"] = type(exc).__name__
    path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
