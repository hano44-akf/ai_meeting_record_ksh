import csv
from pathlib import Path

from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

DEFAULTS = {
    "model": "",
    "device": "auto",
    "language": "ko",
    "personal": True,
    "cooldown": 10,
    "threshold": 100,
    "alarm": "screen",
    "seconds": 3,
    "opacity": 25,
    "monitor": 0,
    "diar_exe": "",
    "diar_model": "",
    "diar_after": True,
    "diar_live": True,
    "profile": "low",
    "scope": "monitor",
    "terms": [
        "Maxwell",
        "Motor-CAD",
        "BLDC",
        "PMSM",
        "FOC",
        "PWM",
        "역기전력",
        "코깅 토크",
        "N48UH",
        "35PN440",
    ],
    "keywords": [
        ["역기전력", "역기 전력", "Back EMF", "BEMF"],
        ["코깅 토크", "cogging torque"],
        ["Maxwell"],
    ],
}


def choose(combo, value):
    index = combo.findData(value)
    if index >= 0:
        combo.setCurrentIndex(index)


class Settings(QDialog):
    def __init__(self, parent, saved):
        super().__init__(parent)
        self.setWindowTitle("설정")
        self.resize(650, 400)
        self.fields = {}
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        def tab(name):
            widget = QWidget()
            tabs.addTab(widget, name)
            return QFormLayout(widget)

        def combo(form, key, label, items):
            box = QComboBox()
            for name, value in items:
                box.addItem(name, value)
            choose(box, saved[key])
            self.fields[key] = box.currentData
            form.addRow(label, box)

        def path(form, key, label, directory=False):
            field = QLineEdit(saved[key])
            button = QPushButton("찾아보기")
            row = QHBoxLayout()
            row.addWidget(field)
            row.addWidget(button)

            def select():
                selected = (
                    QFileDialog.getExistingDirectory(self, label, field.text())
                    if directory
                    else QFileDialog.getOpenFileName(self, label, field.text())[0]
                )
                if selected:
                    field.setText(selected)

            button.clicked.connect(select)
            self.fields[key] = lambda: field.text().strip()
            form.addRow(label, row)

        ai = tab("음성 인식")
        path(ai, "model", "모델 폴더 (비워 두면 자동)", True)
        combo(
            ai,
            "device",
            "연산 장치",
            [
                ("자동 · GPU 우선", "auto"),
                ("CPU · int8", "cpu"),
                ("NVIDIA CUDA · int8_float16", "cuda"),
            ],
        )
        combo(
            ai,
            "language",
            "언어",
            [("한국어 중심", "ko"), ("영어 중심", "en"), ("자동 감지", "")],
        )
        combo(
            ai,
            "profile",
            "종료 후 검토",
            [
                ("저부하", "low"),
                ("표준 · 불확실 구간", "standard"),
                ("고정확도 · 전체", "accurate"),
            ],
        )
        personal = QCheckBox("개인 마이크의 발언을 '나'로 표시")
        personal.setChecked(saved["personal"])
        ai.addRow(personal)
        self.fields["personal"] = personal.isChecked
        path(ai, "diar_exe", "NeMo 실행 파일 (비워 두면 자동)")
        path(ai, "diar_model", "Nemotron GGUF (비워 두면 자동)")
        diar_after = QCheckBox("녹음 종료 후 화자 자동 구분")
        diar_after.setChecked(saved["diar_after"])
        self.fields["diar_after"] = diar_after.isChecked
        ai.addRow(diar_after)
        diar_live = QCheckBox("녹음 중 임시 화자 번호 표시")
        diar_live.setChecked(saved["diar_live"])
        self.fields["diar_live"] = diar_live.isChecked
        ai.addRow(diar_live)

        words = tab("전문용어와 키워드")
        for key, label, lines in (
            ("terms", "전문용어 (줄당 하나)", saved["terms"]),
            (
                "keywords",
                "키워드 | 유사어 (#으로 비활성화)",
                [" | ".join(s) for s in saved["keywords"]],
            ),
        ):
            editor = QPlainTextEdit("\n".join(lines))
            words.addRow(label, editor)
            self.fields[key] = lambda editor=editor: editor.toPlainText()
            button = QPushButton("TXT / CSV 불러오기")
            button.clicked.connect(
                lambda checked=False, editor=editor, key=key: self.import_list(
                    editor, key
                )
            )
            words.addRow(button)

        alarm = tab("알림 및 캡처")
        combo(
            alarm,
            "alarm",
            "알림",
            [
                ("화면만", "screen"),
                ("소리만", "sound"),
                ("둘 다", "both"),
                ("끄기", "off"),
            ],
        )
        combo(
            alarm,
            "monitor",
            "대상 모니터",
            [(s.name(), i) for i, s in enumerate(QApplication.screens())],
        )
        combo(
            alarm,
            "scope",
            "캡처 대상",
            [
                ("선택 모니터", "monitor"),
                ("전체 화면", "all"),
                ("이 프로그램 창", "window"),
                ("영역 선택", "region"),
            ],
        )
        for key, label, lo, hi in (
            ("cooldown", "재알림 대기 (초)", 0, 180),
            ("seconds", "화면 표시 (초)", 1, 20),
            ("opacity", "배경 불투명도 %", 0, 60),
            ("threshold", "유사도 % (100 = 정확 일치)", 70, 100),
        ):
            field = QSpinBox()
            field.setRange(lo, hi)
            field.setValue(saved[key])
            self.fields[key] = field.value
            alarm.addRow(label, field)
        test = QPushButton("알림 시험")
        test.clicked.connect(lambda: parent.show_alarm(self.values()))
        alarm.addRow(test)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("저장")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self):
        values = {key: get() for key, get in self.fields.items()}
        values["terms"] = [s.strip() for s in values["terms"].splitlines() if s.strip()]
        values["keywords"] = [
            [s.strip() for s in line.split("|") if s.strip()]
            for line in values["keywords"].splitlines()
            if line.strip(" |") and not line.lstrip().startswith("#")
        ]
        return values

    def import_list(self, editor, key):
        path, _ = QFileDialog.getOpenFileName(
            self, "목록 불러오기", "", "텍스트/CSV (*.txt *.csv)"
        )
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8-sig")
            if Path(path).suffix.lower() == ".csv":
                rows = csv.reader(text.splitlines())
                text = (
                    "\n".join(" | ".join(row) for row in rows)
                    if key == "keywords"
                    else "\n".join(v for row in rows for v in row)
                )
            editor.appendPlainText(text)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "불러오기 실패", str(exc))
