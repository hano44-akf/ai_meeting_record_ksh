"""Manual capture and focus-safe visual alerts."""

import sqlite3
import uuid
import winsound

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QRubberBand, QWidget

from .storage import connect, stamp


class Region(QWidget):
    def __init__(self, screen, pixmap, save):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.pixmap, self.save = pixmap, save
        self.origin = QPoint()
        self.band = QRubberBand(QRubberBand.Shape.Rectangle, self)

    def paintEvent(self, _event):
        from PySide6.QtGui import QPainter

        QPainter(self).drawPixmap(self.rect(), self.pixmap)

    def mousePressEvent(self, event):
        self.origin = event.position().toPoint()
        self.band.setGeometry(QRect(self.origin, self.origin))
        self.band.show()

    def mouseMoveEvent(self, event):
        self.band.setGeometry(
            QRect(self.origin, event.position().toPoint()).normalized()
        )

    def mouseReleaseEvent(self, event):
        rect = (
            QRect(self.origin, event.position().toPoint())
            .normalized()
            .intersected(self.rect())
        )
        if rect.width() >= 3 and rect.height() >= 3:
            sx, sy = (
                self.pixmap.width() / self.width(),
                self.pixmap.height() / self.height(),
            )
            self.save(
                self.pixmap.copy(
                    round(rect.x() * sx),
                    round(rect.y() * sy),
                    round(rect.width() * sx),
                    round(rect.height() * sy),
                )
            )
        self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()


class Visuals:
    def __init__(self, window):
        self.window = window
        self.overlay = self.region = None
        self.capturing = False

    def screen(self, settings):
        screens = QApplication.screens()
        return screens[min(max(0, settings["monitor"] or 0), len(screens) - 1)]

    def alarm(self, settings):
        if settings["alarm"] in ("sound", "both"):
            try:
                winsound.PlaySound(
                    "SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC
                )
            except RuntimeError:
                pass
        if self.capturing or settings["alarm"] not in ("screen", "both"):
            return
        self.dismiss()
        flags = Qt.WindowType
        overlay = QWidget(
            None,
            flags.FramelessWindowHint
            | flags.Tool
            | flags.WindowStaysOnTopHint
            | flags.WindowTransparentForInput
            | flags.WindowDoesNotAcceptFocus,
        )
        overlay.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        overlay.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        overlay.setGeometry(self.screen(settings).geometry())
        frame = QWidget(overlay)
        frame.setGeometry(overlay.rect())
        frame.setStyleSheet(
            f"background:rgba(239,51,70,{round(settings['opacity'] * 2.55)}); border:7px solid #eb3346;"
        )
        self.overlay = overlay
        overlay.show()
        QTimer.singleShot(
            settings["seconds"] * 1000,
            lambda: self.dismiss() if self.overlay is overlay else None,
        )

    def dismiss(self):
        if self.overlay:
            self.overlay.close()
            self.overlay.deleteLater()
            self.overlay = None

    def capture(self, folder, at, settings):
        if self.capturing:
            return
        self.capturing = True
        self.dismiss()
        QTimer.singleShot(120, lambda: self.take(folder, at, settings))

    def take(self, folder, at, settings):
        try:
            scope, screen = settings["scope"], self.screen(settings)
            if scope == "all":
                from mss import MSS

                with MSS() as capture:
                    shot = capture.grab(capture.monitors[0])
                    image = QImage(
                        shot.rgb,
                        shot.width,
                        shot.height,
                        shot.width * 3,
                        QImage.Format.Format_RGB888,
                    )
                    pixmap = QPixmap.fromImage(image.copy())
            elif scope == "window":
                pixmap = self.window.screen().grabWindow(int(self.window.winId()))
            else:
                pixmap = screen.grabWindow(0)
            if pixmap.isNull():
                raise OSError("화면을 읽을 수 없습니다.")
            if scope == "region":
                self.region = Region(
                    screen, pixmap, lambda cropped: self.save(folder, at, cropped)
                )
                self.region.show()
                self.region.activateWindow()
            else:
                self.save(folder, at, pixmap)
        except Exception as exc:
            self.window.status.setText(f"화면 캡처 실패 · {exc}")
        finally:
            self.capturing = False

    def save(self, folder, at, pixmap):
        name = "capture_" + uuid.uuid4().hex[:12] + ".png"
        path = folder / "captures" / name
        if not pixmap.save(str(path), "PNG"):
            self.window.status.setText("화면 캡처를 저장하지 못했습니다.")
            return
        try:
            with connect(folder) as db:
                db.execute("INSERT INTO captures VALUES (?,?)", (name, at))
        except sqlite3.Error as exc:
            self.window.status.setText(f"캡처 기록 실패 · {exc}")
            return
        self.window.status.setText(f"화면 캡처 저장 · {stamp(at)}")
