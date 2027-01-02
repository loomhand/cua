import json
import sys

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QMainWindow, QPushButton, QSizePolicy

log = open(sys.argv[1], "a", buffering=1)


def note(kind, t=None):
    log.write(json.dumps({"e": kind, "t": t}) + "\n")


class Button(QPushButton):
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            note("down", event.timestamp())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            note("up", event.timestamp())
        super().mouseReleaseEvent(event)


app = QApplication(sys.argv[:1])
window = QMainWindow()
window.setWindowTitle("hold-qt")
button = Button("qt")
button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
button.clicked.connect(lambda _: note("click"))
window.setCentralWidget(button)
window.setGeometry(480, 60, 300, 200)
window.show()
app.exec_()
