import json
import sys
from pathlib import Path


def main():
    if len(sys.argv) == 6 and sys.argv[1] == "--worker":
        _, _, mode, folder, config, events = sys.argv
        with Path(events).open("a", encoding="utf-8") as log:
            try:
                settings = json.loads(Path(config).read_text(encoding="utf-8"))
                if mode == "diar":
                    from meeting_recorder.speakers import run

                    run(Path(folder), settings)
                    log.write(
                        json.dumps(
                            {
                                "kind": "ready",
                                "backend": "NeMo Speech · 종료 후 화자 구분 완료",
                            }
                        )
                        + "\n"
                    )
                else:
                    if mode == "diar-live":
                        from meeting_recorder.live_speakers import run

                        events_iter = run(Path(folder), settings)
                    else:
                        from meeting_recorder.stt import run

                        events_iter = run(Path(folder), settings, mode)
                    for event in events_iter:
                        log.write(json.dumps(event) + "\n")
                        log.flush()
            except Exception as exc:
                log.write(
                    json.dumps(
                        {"kind": "error", "message": str(exc) or type(exc).__name__}
                    )
                    + "\n"
                )
                return 1
        return 0
    if len(sys.argv) > 1 and sys.argv[1] == "--diagnose":
        from meeting_recorder.diagnostics import write

        write(
            Path(sys.argv[2]) if len(sys.argv) > 2 else Path.cwd() / "diagnostics.json"
        )
        return 0
    from meeting_recorder.ui import run

    return run("--smoke" in sys.argv)


if __name__ == "__main__":
    sys.exit(main())
