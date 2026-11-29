"""Korean Windows desktop interface."""

import json
import os
import sqlite3
import sys
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import QLockFile, QProcess, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import __version__, storage
from .audio import Recorder, available
from .keywords import update_alerts
from .live_speakers import current_label, dll_path, index_turns
from .settings import DEFAULTS, Settings, choose
from .speakers import diarization_paths
from .stt import TURBO, model_path, ready
from .visual import Visuals

TRACK_NAMES = {"mic": "마이크", "output": "PC 소리"}


class Window(QMainWindow):
    audio_event = Signal(str, object)
    export_finished = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("AI 회의 기록 · " + __version__)
        self.resize(1100, 700)
        self.config = (
            Path(
                QStandardPaths.writableLocation(
                    QStandardPaths.StandardLocation.AppLocalDataLocation
                )
            )
            / "settings.json"
        )
        self.saved = dict(DEFAULTS)
        try:
            self.saved.update(json.loads(self.config.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            pass
        self.base = (
            Path(sys.executable).parent
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent.parent
        )
        self.recorder = self.folder = self.worker = self.live_worker = None
        self.busy = self.paused = self.started = False
        self.displayed_alerts = set()
        self.last_rows = None
        self.visuals = Visuals(self)
        self.build_ui()
        self.audio_event.connect(self.handle_audio)
        self.export_finished.connect(self.export_complete)
        self.timer = QTimer(self, interval=350)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, activated=self.capture)
        QShortcut(QKeySequence("Escape"), self, activated=self.visuals.dismiss)
        self.refresh_devices()
        self.controls()

    @staticmethod
    def button(layout, text, slot):
        button = QPushButton(text)
        button.clicked.connect(slot)
        layout.addWidget(button)
        return button

    def build_ui(self):
        self.setCentralWidget(QWidget())
        outer = QVBoxLayout(self.centralWidget())
        outer.setContentsMargins(24, 20, 24, 18)
        outer.setSpacing(11)
        title = QLabel("회의 기록", objectName="title")
        outer.addWidget(title)
        outer.addWidget(QLabel("참여자에게 녹음을 알린 뒤 시작하세요."))
        row = QHBoxLayout()
        outer.addLayout(row)
        self.start_button = self.button(row, "●  녹음 시작", self.start)
        self.start_button.setObjectName("record")
        self.pause_button = self.button(row, "일시정지", self.pause)
        self.stop_button = self.button(row, "녹음 종료", self.stop)
        self.capture_button = self.button(row, "화면 캡처", self.capture)
        self.settings_button = self.button(row, "설정", self.settings)
        row.addStretch()
        self.clock = QLabel("00:00:00", objectName="clock")
        row.addWidget(self.clock)
        row = QHBoxLayout()
        outer.addLayout(row)
        self.devices = {}
        for track, label in TRACK_NAMES.items():
            row.addWidget(QLabel(label))
            box = self.devices[track] = QComboBox()
            box.setMinimumContentsLength(15)
            box.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            row.addWidget(box, 1)
        self.refresh_button = self.button(row, "장치 새로고침", self.refresh_devices)
        outer.addWidget(
            QLabel(
                "PC 소리를 켜면 선택한 출력 장치에서 재생하는 다른 앱 소리도 녹음됩니다."
            )
        )
        row = QHBoxLayout()
        outer.addLayout(row)
        self.root = QLineEdit(
            self.saved.get("root", str(Path.home() / "AI-Meeting-Recordings"))
        )
        row.addWidget(QLabel("저장 폴더"))
        row.addWidget(self.root, 1)
        self.browse_button = self.button(row, "변경", self.browse)
        self.button(row, "폴더 열기", self.open_folder)
        self.recover_button = self.button(row, "기존 회의 열기", self.recover)
        row = QHBoxLayout()
        outer.addLayout(row)
        self.search = QLineEdit(placeholderText="자막 또는 화자 검색")
        self.search.textChanged.connect(self.refresh_rows)
        row.addWidget(self.search, 1)
        self.scroll = QCheckBox("자동 스크롤", checked=True)
        row.addWidget(self.scroll)
        self.button(row, "발언 수정", self.edit)
        self.button(row, "발언 복사", self.copy)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        self.table = self.table_with(["시각", "화자", "내용", "상태"], 2)
        self.table.doubleClicked.connect(self.edit)
        self.alerts = self.table_with(["시각", "키워드", "화자", "상태"], 1)
        self.tabs.addTab(self.table, "자막")
        self.final_preview = QPlainTextEdit(readOnly=True)
        self.final_preview.setPlaceholderText(
            "녹음 종료 후 문장·쉼·화자에 맞춰 정리된 회의록이 표시됩니다."
        )
        self.tabs.addTab(self.alerts, "키워드 이력")
        self.tabs.addTab(self.final_preview, "최종 회의록")
        self.tabs.currentChanged.connect(self.refresh_final)
        row = QHBoxLayout()
        outer.addLayout(row)
        self.retry_button = self.button(
            row, "자막 다시 인식", lambda: self.manual_worker("accurate")
        )
        self.diar_button = self.button(
            row, "화자 분석", lambda: self.manual_worker("diar")
        )
        row.addStretch()
        self.mode = QComboBox()
        for label, value in (("TXT + WAV", "both"), ("WAV만", "wav"), ("TXT만", "txt")):
            self.mode.addItem(label, value)
        choose(self.mode, self.saved.get("export", "both"))
        row.addWidget(self.mode)
        self.save_button = self.button(row, "파일 내보내기", self.export)
        row = QHBoxLayout()
        outer.addLayout(row)
        self.meters = {}
        for track, label in TRACK_NAMES.items():
            meter = self.meters[track] = QProgressBar(value=0)
            row.addWidget(QLabel(label))
            row.addWidget(meter, 1)
        self.disk = QLabel()
        row.addWidget(self.disk)
        self.status = QLabel("대기 중", wordWrap=True)
        self.backend = QLabel("자막 모델 미지정", wordWrap=True)
        outer.addWidget(self.status)
        outer.addWidget(self.backend)
        self.live_status = QLabel("실시간 화자 구분 대기", wordWrap=True)
        outer.addWidget(self.live_status)

    @staticmethod
    def table_with(headers, stretch):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setSectionResizeMode(
            stretch, QHeaderView.ResizeMode.Stretch
        )
        table.verticalHeader().hide()
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        return table

    def refresh_devices(self):
        try:
            found = available()
        except (OSError, IOError):
            found = {track: [] for track in TRACK_NAMES}
        for track, box in self.devices.items():
            selected = (
                box.currentData()
                if box.count()
                else self.saved.get(track, next(iter(found[track]), None))
            )
            box.clear()
            box.addItem("사용 안 함", None)
            for name in found[track]:
                box.addItem(name, name)
            choose(box, selected)
        if not any(found.values()):
            self.status.setText(
                "WASAPI 장치가 없습니다. Windows 소리 설정을 확인하세요."
            )
        elif not found["mic"]:
            self.status.setText(
                "마이크 입력 장치가 없습니다. PC 소리 녹음은 가능합니다."
            )

    def save_settings(self):
        self.saved.update(
            root=self.root.text(),
            export=self.mode.currentData(),
            **{t: c.currentData() for t, c in self.devices.items()},
        )
        self.config.parent.mkdir(parents=True, exist_ok=True)
        with storage.atomic_file(self.config, "w", encoding="utf-8") as f:
            json.dump(self.saved, f, ensure_ascii=False, indent=2)

    def settings(self):
        dialog = Settings(self, self.saved)
        if dialog.exec():
            self.saved.update(dialog.values())
            try:
                self.save_settings()
            except OSError as exc:
                self.status.setText(f"설정을 저장하지 못했습니다. {exc}")

    def browse(self):
        path = QFileDialog.getExistingDirectory(
            self, "녹음 저장 폴더", self.root.text()
        )
        if path:
            self.root.setText(path)

    def open_folder(self):
        path = self.folder or Path(self.root.text()).expanduser()
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(path)
        except OSError as exc:
            self.status.setText(f"폴더를 열지 못했습니다. {exc}")

    def controls(self):
        active = self.recorder is not None
        blocked = (
            active
            or self.worker is not None
            or self.live_worker is not None
            or self.busy
        )
        for element in (
            self.start_button,
            self.settings_button,
            self.refresh_button,
            self.root,
            self.browse_button,
            self.recover_button,
            *self.devices.values(),
        ):
            element.setEnabled(not blocked)
        for element in (self.pause_button, self.stop_button, self.capture_button):
            element.setEnabled(active)
        for element in (
            self.retry_button,
            self.diar_button,
            self.save_button,
            self.mode,
        ):
            element.setEnabled(bool(self.folder) and not blocked)

    def start(self):
        selected = {
            t: c.currentData() for t, c in self.devices.items() if c.currentData()
        }
        if not selected:
            self.status.setText("마이크 또는 PC 소리 장치를 선택하세요.")
            return
        try:
            root = Path(self.root.text()).expanduser().resolve()
            if not self.root.text().strip() or root.is_relative_to(self.base):
                raise ValueError("프로그램 폴더 밖의 저장 위치를 선택하세요.")
            self.save_settings()
            self.folder = storage.create(root, self.saved["personal"])
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status.setText(f"회의 폴더를 준비하지 못했습니다. {exc}")
            return
        self.displayed_alerts.clear()
        self.final_preview.clear()
        self.last_rows = None
        self.paused = self.started = False
        self.pause_button.setText("일시정지")
        self.status.setText("입력 장치에 연결 중…")
        self.backend.setText(
            "녹음 모드 · 설정에서 자막 모델 폴더를 지정할 수 있습니다."
        )
        self.recorder = Recorder(self.folder, selected, self.audio_event.emit)
        self.recorder.thread.start()
        if self.has_model("live"):
            self.launch("live")
        tracks = [
            track for track in selected if track != "mic" or not self.saved["personal"]
        ]
        if not self.saved["diar_live"] or not tracks:
            self.live_status.setText(
                "실시간 화자 구분 꺼짐" if tracks else "개인 마이크 · 나"
            )
        elif self.has_diar() and dll_path(self.diar_settings()["diar_exe"]).is_file():
            self.launch_live_speakers(tracks)
        else:
            self.live_status.setText(
                "실시간 화자 구분 · 설정에서 로컬 Nemotron 모델과 NeMo Speech 선택"
            )
        self.controls()

    def pause(self):
        self.paused = not self.paused
        self.recorder.commands.put("pause" if self.paused else "resume")
        self.pause_button.setText("재개" if self.paused else "일시정지")

    def stop(self):
        if self.recorder:
            self.recorder.commands.put("stop")
            for element in (self.stop_button, self.pause_button, self.capture_button):
                element.setEnabled(False)
            self.status.setText("마지막 음성을 저장 중…")

    def handle_audio(self, kind, value):
        if kind == "level":
            track, level = value
            if not self.paused:
                self.meters[track].setValue(level)
        elif kind == "disk":
            self.disk.setText(
                f"여유 {value / 1024**3:.1f} GB"
                + (" · 공간 부족 주의" if value < 1024**3 else "")
            )
        elif kind in ("started", "connected"):
            self.started = True
            self.status.setText("● 녹음 중")
        elif kind in ("gap", "missing"):
            self.status.setText(
                f"{TRACK_NAMES[value]} 입력이 끊겼습니다. 장치 연결을 확인하세요."
            )
            self.meters[value].setValue(0)
        elif kind == "paused":
            self.status.setText("일시정지 · 재개를 누르면 녹음을 계속합니다.")
            for meter in self.meters.values():
                meter.setValue(0)
        elif kind == "error":
            self.started = False
            self.status.setText("녹음 오류 · 저장된 구간은 보존됩니다. " + value)
        elif kind == "finished":
            self.recorder = None
            for meter in self.meters.values():
                meter.setValue(0)
            if self.started:
                self.status.setText(
                    "녹음 종료 · 자막 처리 중"
                    if self.worker
                    else "녹음 종료 · 내보내기를 선택하세요."
                )
            self.controls()

    def launch_live_speakers(self, tracks):
        self.live_config = self.folder / "worker-diar-live.json"
        self.live_events = self.folder / "worker-diar-live.jsonl"
        try:
            self.live_config.write_text(
                json.dumps(
                    {**self.saved, **self.diar_settings(), "live_tracks": tracks}
                ),
                encoding="utf-8",
            )
        except OSError as exc:
            self.live_status.setText(f"실시간 화자 구분을 시작하지 못했습니다. {exc}")
            return
        self.live_status.setText("실시간 화자 모델 불러오는 중…")
        self.live_worker = QProcess(self)
        self.live_worker.finished.connect(self.live_finished)
        self.live_worker.errorOccurred.connect(self.live_process_error)
        args = [] if getattr(sys, "frozen", False) else [str(self.base / "main.py")]
        self.live_worker.start(
            sys.executable,
            [
                *args,
                "--worker",
                "diar-live",
                str(self.folder),
                str(self.live_config),
                str(self.live_events),
            ],
        )

    def poll_live_status(self):
        try:
            lines = self.live_events.read_text(encoding="utf-8").splitlines()
            if lines:
                event = json.loads(lines[-1])
                if event["kind"] == "ready":
                    self.live_status.setText(event["backend"])
                elif event["kind"] == "error":
                    self.live_status.setText(
                        "실시간 화자 구분 실패 · " + event["message"]
                    )
        except (OSError, ValueError):
            pass

    def live_process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.live_finished(1)

    def live_finished(self, code, *_):
        self.poll_live_status()
        if code == 0:
            self.live_status.setText(
                "실시간 화자 구분 종료 · 최종 화자 번호와 다를 수 있습니다."
            )
        elif "실패" not in self.live_status.text():
            self.live_status.setText(
                "실시간 화자 구분 실패 · 녹음과 자막은 계속 처리합니다."
            )
        process, self.live_worker = self.live_worker, None
        if process:
            process.deleteLater()
        for path in (self.live_config, self.live_events):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        self.refresh_rows()
        self.controls()

    def refresh_final(self, *_):
        if not self.folder or self.recorder or self.worker:
            return
        try:
            self.final_preview.setPlainText(storage.transcript_text(self.folder))
        except (OSError, sqlite3.Error) as exc:
            self.status.setText(f"최종 회의록 미리 보기를 열지 못했습니다. {exc}")

    def diar_settings(self):
        return diarization_paths(self.base, self.saved)

    def has_diar(self):
        exe, model = (Path(value) for value in self.diar_settings().values())
        return exe.is_file() and model.is_file() and model.suffix.lower() == ".gguf"

    def has_model(self, mode):
        return ready(
            model_path(self.saved, self.base / "models", self.saved["device"], mode)
        )

    def launch(self, mode):
        token = uuid.uuid4().hex
        self.work_config = self.folder / ("worker-" + token + ".json")
        self.work_events = self.folder / ("worker-" + token + ".jsonl")
        self.events_offset = 0
        try:
            config = (
                {**self.saved, **self.diar_settings()} if mode == "diar" else self.saved
            )
            self.work_config.write_text(json.dumps(config), encoding="utf-8")
        except OSError as exc:
            self.backend.setText(f"처리를 시작하지 못했습니다. {exc}")
            return
        self.work_mode, self.worker_error, self.worker_model = mode, False, None
        self.backend.setText(
            "화자 모델 실행 준비 중…" if mode == "diar" else "자막 모델 불러오는 중…"
        )
        self.worker = QProcess(self)
        self.worker.finished.connect(self.worker_finished)
        self.worker.errorOccurred.connect(self.process_error)
        args = [] if getattr(sys, "frozen", False) else [str(self.base / "main.py")]
        self.worker.start(
            sys.executable,
            [
                *args,
                "--worker",
                mode,
                str(self.folder),
                str(self.work_config),
                str(self.work_events),
            ],
        )
        self.controls()

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.worker_finished(1)

    def read_events(self):
        if not self.worker or not self.work_events.exists():
            return
        with self.work_events.open("rb") as f:
            f.seek(self.events_offset)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break
                self.events_offset += len(raw)
                event = json.loads(raw)
                if event["kind"] == "ready":
                    self.worker_model = event.get("model")
                    self.backend.setText(event["backend"])
                elif event["kind"] == "progress" and self.recorder:
                    lag = max(0, self.recorder.elapsed() - event["start"])
                    self.backend.setText(
                        self.backend.text().split(" · 처리 지연")[0]
                        + f" · 처리 지연 약 {lag:.1f}초"
                    )
                elif event["kind"] == "error":
                    self.worker_error = True
                    self.backend.setText(f"처리 실패 · {event['message']}")

    def worker_finished(self, code, *_):
        try:
            self.read_events()
        except (OSError, ValueError):
            pass
        process, self.worker = self.worker, None
        if process:
            process.deleteLater()
        for path in (self.work_config, self.work_events):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        if code and not self.worker_error:
            self.backend.setText(
                "처리가 중단되었습니다. 저장된 음성으로 다시 시도하세요."
            )
        if code == 0:
            profile = self.saved["profile"]
            use_turbo_for_final = (
                not self.saved["model"]
                and self.worker_model != TURBO
                and ready(self.base / "models" / TURBO)
            )
            if self.work_mode == "live" and (
                use_turbo_for_final or profile in ("standard", "accurate")
            ):
                self.status.setText("종료 후 자막 검토 중…")
                self.launch("accurate" if use_turbo_for_final else profile)
            elif (
                self.work_mode in ("live", "standard", "accurate")
                and self.saved["diar_after"]
                and self.has_diar()
            ):
                self.status.setText("종료 후 화자를 구분하는 중…")
                self.launch("diar")
            else:
                self.status.setText("처리 완료 · 내보내기를 선택하세요.")
        self.refresh_rows()
        self.refresh_final()
        self.controls()

    def manual_worker(self, mode):
        if not self.folder or self.recorder or self.worker:
            return
        if mode == "diar" and not self.has_diar():
            self.backend.setText(
                "설정에서 NeMo Speech 실행 파일과 화자 구분용 GGUF를 선택하세요."
            )
            return
        if mode != "diar" and not self.has_model(mode):
            self.backend.setText("설정에서 Whisper 모델 폴더를 선택하세요.")
            return
        self.launch(mode)

    def recover(self):
        path = QFileDialog.getExistingDirectory(
            self, "기존 회의 폴더 선택", self.root.text()
        )
        if not path:
            return
        folder = Path(path)
        if not (folder / "meeting.sqlite3").exists():
            self.status.setText("회의 데이터베이스가 있는 폴더를 선택하세요.")
            return
        try:
            storage.recover(folder)
            with storage.connect(folder) as db:
                elapsed = db.execute("SELECT elapsed FROM metadata").fetchone()[0]
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status.setText(f"회의를 열지 못했습니다. {exc}")
            return
        self.folder = folder
        self.clock.setText(storage.stamp(elapsed))
        self.status.setText(f"회의 열림 · {folder.name}")
        self.last_rows = None
        self.refresh_rows()
        self.refresh_final()
        self.controls()

    def refresh_rows(self):
        if not self.folder:
            return
        try:
            with storage.connect(self.folder) as db:
                rows = db.execute(
                    "SELECT id,track,start,end,speaker,speaker_confirmed,text,edited,reviewed FROM captions ORDER BY start,id"
                ).fetchall()
                turns = {}
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='live_speaker_turns'"
                ).fetchone():
                    for track, start, end, identity in db.execute(
                        "SELECT * FROM live_speaker_turns ORDER BY start"
                    ):
                        turns.setdefault(track, []).append((start, end, identity))
                turns = index_turns(turns)
                rows = [dict(row) for row in rows]
                for row in rows:
                    row["speaker"] = current_label(
                        turns,
                        row["track"],
                        row["start"],
                        row["end"],
                        row["speaker"],
                        row["speaker_confirmed"],
                    )
                alerts = db.execute("""
                    SELECT a.*,u.start,u.end,u.track,u.speaker,u.speaker_confirmed
                    FROM alerts a JOIN captions u ON a.caption=u.id
                    ORDER BY u.start DESC
                """).fetchall()
                alerts = [dict(row) for row in alerts]
                for row in alerts:
                    row["speaker"] = current_label(
                        turns,
                        row["track"],
                        row["start"],
                        row["end"],
                        row["speaker"],
                        row["speaker_confirmed"],
                    )
        except sqlite3.Error as exc:
            self.backend.setText(f"자막을 읽지 못했습니다. {exc}")
            return
        query = self.search.text().strip().casefold()
        signature = (
            query,
            [tuple(row.values()) for row in rows],
            [tuple(row.values()) for row in alerts],
        )
        if signature == self.last_rows:
            return
        self.last_rows = signature
        selected = self.table.item(self.table.currentRow(), 0)
        selected_id = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        rows = [
            row
            for row in rows
            if query in (row["speaker"] + " " + row["text"]).casefold()
        ]
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            values = (
                storage.stamp(row["start"]),
                row["speaker"],
                row["text"],
                "수정됨" if row["edited"] else "확정" if row["reviewed"] else "초안",
            )
            for j, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, row["id"])
                item.setToolTip(value)
                self.table.setItem(i, j, item)
            if row["id"] == selected_id:
                self.table.selectRow(i)
        if self.scroll.isChecked() and selected_id is None and not query:
            self.table.scrollToBottom()
        self.alerts.setRowCount(len(alerts))
        for i, row in enumerate(alerts):
            mark = (
                "오인식 정정"
                if row["corrected"]
                else "알림"
                if row["fired"]
                else "감지"
            )
            for j, value in enumerate(
                (storage.stamp(row["start"]), row["keyword"], row["speaker"], mark)
            ):
                self.alerts.setItem(i, j, QTableWidgetItem(value))
            key = (row["caption"], row["keyword"])
            if (
                self.recorder
                and not self.paused
                and row["fired"]
                and not row["corrected"]
                and key not in self.displayed_alerts
            ):
                self.displayed_alerts.add(key)
                self.show_alarm(self.saved)
        self.tabs.setTabText(1, f"키워드 이력 ({len(alerts)})")

    def edit(self):
        index = self.table.currentRow()
        if index < 0 or not self.table.item(index, 0):
            return
        uid = self.table.item(index, 0).data(Qt.ItemDataRole.UserRole)
        dialog = QDialog(self)
        dialog.setWindowTitle("발언 수정")
        dialog.resize(500, 250)
        form = QFormLayout(dialog)
        text = QPlainTextEdit(self.table.item(index, 2).text())
        displayed = self.table.item(index, 1).text()
        speaker = QLineEdit(displayed)
        form.addRow("화자", speaker)
        form.addRow("내용", text)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            name = speaker.text().strip() or "화자 미확정"
            with storage.connect(self.folder) as db:
                if name == displayed:
                    name = db.execute(
                        "SELECT speaker FROM captions WHERE id=?", (uid,)
                    ).fetchone()[0]
                db.execute(
                    "UPDATE captions SET text=?,speaker=?,edited=1,"
                    "speaker_confirmed=CASE WHEN speaker<>? THEN 1 ELSE speaker_confirmed END WHERE id=?",
                    (text.toPlainText(), name, name, uid),
                )
                at = db.execute(
                    "SELECT start FROM captions WHERE id=?", (uid,)
                ).fetchone()[0]
                update_alerts(
                    db,
                    uid,
                    at,
                    text.toPlainText(),
                    self.saved["keywords"],
                    self.saved["cooldown"],
                    self.saved["threshold"],
                    False,
                )
            self.refresh_rows()

    def copy(self):
        selected = sorted({item.row() for item in self.table.selectedItems()})
        QApplication.clipboard().setText(
            "\n\n".join(
                f"[{self.table.item(i, 0).text()}] {self.table.item(i, 1).text()}\n{self.table.item(i, 2).text()}"
                for i in (selected or range(self.table.rowCount()))
            )
        )

    def capture(self):
        if self.recorder and self.capture_button.isEnabled():
            self.visuals.capture(self.folder, self.recorder.elapsed(), dict(self.saved))

    def show_alarm(self, settings):
        self.visuals.alarm(settings)

    def export(self):
        folder, mode = self.folder, self.mode.currentData()
        self.busy = True
        self.status.setText("파일을 내보내는 중…")
        self.controls()

        def job():
            try:
                self.export_finished.emit(storage.export(folder, mode), None)
            except Exception as exc:
                self.export_finished.emit(None, str(exc))

        threading.Thread(target=job, daemon=True).start()

    def export_complete(self, paths, error):
        self.busy = False
        if error:
            self.status.setText("내보내기 실패 · " + error)
        else:
            self.status.setText(
                f"저장 완료 · {len(paths)}개 파일"
                if paths
                else "녹음된 음성이 없습니다."
            )
        self.controls()

    def tick(self):
        if self.recorder:
            self.clock.setText(storage.stamp(self.recorder.elapsed()))
        try:
            self.read_events()
            if self.live_worker:
                self.poll_live_status()
            if self.recorder or self.worker or self.live_worker:
                self.refresh_rows()
        except (OSError, ValueError) as exc:
            self.backend.setText(f"처리 상태 읽기 실패 · {exc}")

    def closeEvent(self, event):
        if self.recorder:
            if (
                QMessageBox.question(self, "녹음 중", "녹음을 종료하고 저장할까요?")
                == QMessageBox.StandardButton.Yes
            ):
                self.stop()
            event.ignore()
        elif self.worker or self.live_worker or self.busy:
            self.status.setText("작업이 끝난 후 창을 닫을 수 있습니다.")
            event.ignore()
        else:
            self.visuals.dismiss()
            try:
                self.save_settings()
            except OSError:
                pass
            event.accept()


def run(smoke=False):
    app = QApplication(sys.argv)
    app.setApplicationName("AI-Meeting-Recorder")
    app.setStyle("Fusion")
    app.setStyleSheet("""
        QWidget { background:#131820; color:#eaf0fa; font:10pt 'Malgun Gothic'; }
        QLabel#title { font-size:26pt; font-weight:bold; }
        QLabel#clock { font-size:20pt; color:#c8dcff; font-weight:bold; }
        QPushButton { background:#273344; border:1px solid #405169; padding:7px 12px; border-radius:6px; }
        QPushButton:hover { background:#344963; } QPushButton:disabled { color:#8998aa; background:#202832; }
        QPushButton#record:enabled { background:#b32740; border-color:#c94356; }
        QLineEdit,QComboBox,QPlainTextEdit,QSpinBox { background:#1c2430; padding:5px; }
        QTableWidget { background:#1a202b; alternate-background-color:#202a37; gridline-color:#354257; }
        QTableWidget::item:selected { background:#334f73; }
        QHeaderView::section { background:#28394f; color:#fff; padding:5px; border:0; }
        QProgressBar { background:#253143; text-align:center; }
        QProgressBar::chunk { background:#268367; }
        QTabBar::tab { background:#202a37; padding:7px 13px; }
        QTabBar::tab:selected { background:#334967; }
    """)
    lock = None
    if not smoke:
        root = Path(
            QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppLocalDataLocation
            )
        )
        root.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(root / "recorder.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            QMessageBox.information(
                None, "AI 회의 기록", "이미 실행 중인 프로그램 창을 열어 주세요."
            )
            return 1
    window = Window()
    window.show()
    if smoke:
        QTimer.singleShot(700, app.quit)
    result = app.exec()
    if lock is not None:
        lock.unlock()
    return result
