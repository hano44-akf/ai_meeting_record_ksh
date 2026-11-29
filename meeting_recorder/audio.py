"""WASAPI input callbacks feed a bounded writer queue."""

import queue
import shutil
import threading
import time

import numpy as np
import pyaudiowpatch as pa

from .storage import connect, write_clip

CLIP_SECONDS = 4.5


def devices(audio):
    host = audio.get_host_api_info_by_type(pa.paWASAPI)
    found = {"mic": [], "output": []}
    for item in audio.get_device_info_generator():
        if item["hostApi"] != host["index"] or not item["maxInputChannels"]:
            continue
        found["output" if item["isLoopbackDevice"] else "mic"].append(item)
    return found


def available():
    with pa.PyAudio() as audio:
        found = devices(audio)
        return {track: [d["name"] for d in rows] for track, rows in found.items()}


class Recorder:
    def __init__(self, folder, selected, report):
        self.folder, self.selected, self.report = folder, selected, report
        self.events = queue.Queue(maxsize=500)
        self.commands = queue.Queue()
        self.origin = time.monotonic()
        self.failed = False
        self.thread = threading.Thread(target=self.run, daemon=True)

    def elapsed(self):
        return time.monotonic() - self.origin

    def run(self):
        buffers = {}
        streams = {}
        audio = None
        paused = False
        active_once = False
        last_check = 0
        attempt = 0
        stopped = False

        def write(track):
            start, rate, channels, data = buffers.pop(track)
            if data:
                write_clip(self.folder, track, start, rate, channels, data)

        def consume(packet):
            track, at, rate, channels, pcm, status = packet
            if status:
                self.report("gap", track)
            if track in buffers:
                start, old_rate, old_channels, data = buffers[track]
                expected = start + len(data) / (2 * old_rate * old_channels)
                if (rate, channels) != (old_rate, old_channels) or abs(
                    expected - at
                ) > 0.075:
                    write(track)
            if track not in buffers:
                buffers[track] = (at, rate, channels, bytearray())
            data = buffers[track][3]
            data.extend(pcm)
            values = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
            if values.size:
                self.report(
                    "level", (track, int(min(100, np.sqrt(np.mean(values**2)) / 150)))
                )
            if len(data) >= CLIP_SECONDS * rate * channels * 2:
                write(track)

        def close_inputs():
            for stream in streams.values():
                try:
                    stream.abort_stream() if hasattr(
                        stream, "abort_stream"
                    ) else stream.stop_stream()
                except OSError:
                    pass
                try:
                    stream.close()
                except OSError:
                    pass
            streams.clear()
            while not self.events.empty():
                consume(self.events.get_nowait())
            for track in tuple(buffers):
                write(track)

        def open_input(track, name, options):
            item = next((opt for opt in options if opt["name"] == name), None)
            if not item:
                self.report("missing", track)
                return
            rate = int(item["defaultSampleRate"])
            channels = min(2, item["maxInputChannels"])

            def callback(pcm, frames, times, status):
                # PortAudio supplies stream-clock ADC and callback times.
                delta = times["current_time"] - times["input_buffer_adc_time"]
                if not 0 <= delta <= 0.5:
                    delta = frames / rate
                at = max(0, self.elapsed() - delta)
                try:
                    if pcm:
                        self.events.put_nowait((track, at, rate, channels, pcm, status))
                except queue.Full:
                    self.failed = True
                    return None, pa.paAbort
                return None, pa.paContinue

            try:
                stream = audio.open(
                    format=pa.paInt16,
                    channels=channels,
                    rate=rate,
                    input=True,
                    input_device_index=item["index"],
                    frames_per_buffer=round(rate / 20),
                    stream_callback=callback,
                )
            except OSError:
                self.report("missing", track)
            else:
                streams[track] = stream
                self.report("connected", track)

        try:
            while not stopped:
                try:
                    command = self.commands.get_nowait()
                except queue.Empty:
                    command = None
                if command in ("stop", "pause"):
                    close_inputs()
                    stopped = command == "stop"
                    paused = True
                    self.report("stopped-input" if stopped else "paused", None)
                if command == "resume":
                    paused = False
                    attempt = 0
                if self.failed:
                    raise OSError("녹음 버퍼가 가득 찼습니다.")
                if not paused and time.monotonic() >= attempt:
                    for track, stream in tuple(streams.items()):
                        if not stream.is_active():
                            stream.close()
                            del streams[track]
                            self.report("missing", track)
                    if len(streams) < len(self.selected):
                        if not streams:
                            if audio:
                                audio.terminate()
                            audio = pa.PyAudio()
                        found = devices(audio)
                        for track, name in self.selected.items():
                            if track not in streams:
                                open_input(track, name, found[track])
                    if streams and not active_once:
                        active_once = True
                        self.report("started", None)
                    attempt = time.monotonic() + 2
                if time.monotonic() - last_check >= 2:
                    free = shutil.disk_usage(self.folder).free
                    if free < 64 * 1024**2:
                        close_inputs()
                        raise OSError(
                            "저장 공간이 64 MB 미만입니다. 녹음을 중지했습니다."
                        )
                    self.report("disk", free)
                    last_check = time.monotonic()
                if not stopped:
                    try:
                        consume(self.events.get(timeout=0.05))
                    except queue.Empty:
                        pass
        except Exception as exc:
            self.report("error", str(exc))
        finally:
            try:
                close_inputs()
            except Exception as exc:
                self.report("error", str(exc))
            if audio:
                audio.terminate()
            try:
                with connect(self.folder) as db:
                    db.execute(
                        "UPDATE metadata SET state='stopped',elapsed=?",
                        (self.elapsed(),),
                    )
            finally:
                self.report("finished", None)
