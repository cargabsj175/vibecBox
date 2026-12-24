#!/usr/bin/env python3
"""GUI de vibecBox (PyQt6) — Etapas 2 y 4.

La vista no construye argumentos de QEMU: edita ``VMConfig`` y delega el
lanzamiento en ``qemu.plan_launch`` y ``runner.VMRunner``. La ventana de la VM
la abre QEMU (GTK/SDL); aquí solo se supervisa el proceso y su salida.

Ejecutar:
    .venv/bin/python vibecBox_gui.py
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import cast

try:
    from PyQt6.QtCore import (
        QCoreApplication,
        QObject,
        QSettings,
        QSize,
        Qt,
        QT_VERSION_STR,
        QThread,
        pyqtSignal,
    )
    from PyQt6.QtGui import QAction, QColor, QFontDatabase, QIcon, QPainter, QPixmap
    from PyQt6.QtWidgets import (
        QAbstractItemView,
        QApplication,
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QDockWidget,
        QFileDialog,
        QFormLayout,
        QFrame,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QMainWindow,
        QMessageBox,
        QPlainTextEdit,
        QProgressDialog,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QSpinBox,
        QSplitter,
        QStackedLayout,
        QStyle,
        QTabWidget,
        QToolBar,
        QVBoxLayout,
        QWidget,
        QWizard,
        QWizardPage,
    )
except ModuleNotFoundError as exc:  # pragma: no cover - depende del entorno
    modulo = exc.name or "desconocido"
    if modulo == "PyQt6.sip":
        detalle = (
            "PyQt6 está instalado, pero falta su dependencia 'PyQt6-sip'.\n"
            "Instálala con:\n"
            "  .venv/bin/pip install -r requirements.txt\n"
            "O en el sistema, si vas a usar python3 directamente."
        )
    elif modulo == "PyQt6" or modulo.startswith("PyQt6."):
        detalle = (
            f"La instalación de PyQt6 está incompleta: falta '{modulo}'.\n"
            "Reinstala las dependencias del proyecto con:\n"
            "  .venv/bin/pip install --force-reinstall -r requirements.txt"
        )
    else:
        detalle = f"Falta el módulo '{modulo}' importado por la GUI."
    raise SystemExit(
        f"No se pudo iniciar la GUI: {exc}\n"
        f"{detalle}\n"
        "Si aún no creaste el entorno del proyecto:\n"
        "  python3 -m venv --system-site-packages .venv\n"
        "  .venv/bin/pip install -r requirements.txt"
    ) from exc

import models
import qemu
import runner
import templates as templates_mod
import vibecBox_core as core

LOG = logging.getLogger(__name__)

MIN_QT_VERSION = (6, 4)
DEFAULT_RAM_MAX_MB = 4096
CLOSE_GRACEFUL_TIMEOUT_MS = 2000
CLOSE_KILL_TIMEOUT_MS = 2000
_WAIT_SLICE_MS = 50
LOG_FILE_NAME = "vibecBox.log"
LOG_FILE_MAX_BYTES = 1_048_576
LOG_FILE_BACKUPS = 3
STATE_COLORS = {
    models.VMState.STOPPED: "#8a94a6",
    models.VMState.RUNNING: "#2e9e5b",
    models.VMState.PAUSED: "#c98a1b",
    models.VMState.ERROR: "#c0392b",
}

STYLE = """
QMainWindow { background: #f4f6fa; }
QToolBar { background: #ffffff; border-bottom: 1px solid #dfe4ec; spacing: 6px; padding: 4px; }
QToolBar QToolButton { padding: 6px 10px; border-radius: 6px; }
QToolBar QToolButton:hover { background: #e8effc; }
QListWidget {
    background: #ffffff; border: 1px solid #dfe4ec; border-radius: 8px;
    padding: 4px; outline: 0;
}
QListWidget::item { padding: 8px 10px; border-radius: 6px; }
QListWidget::item:selected { background: #e8effc; color: #1c2b4a; }
QGroupBox {
    background: #ffffff; border: 1px solid #dfe4ec; border-radius: 8px;
    margin-top: 12px; padding: 12px;
    font-weight: 600;
}
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #3b4a63; }
QLabel#ValueLabel { font-weight: 400; color: #24324a; }
QLabel#EmptyLabel { color: #7b8798; font-size: 14px; }
QStatusBar { background: #ffffff; border-top: 1px solid #dfe4ec; }
QStatusBar QLabel { color: #4a586e; padding: 0 8px; }
"""


# --------------------------------------------------------------------------- #
# Información del host
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class HostInfo:
    ram_max_mb: int
    cores_max: int
    kvm_ok: bool
    qemu_path: str | None
    qemu_version: str | None
    img_version: str | None
    display: core.DisplaySupport | None
    ram_error: str | None = None
    qemu_by_arch: dict[str, str | None] = field(default_factory=dict)
    display_by_arch: dict[str, core.DisplaySupport | None] = field(
        default_factory=dict
    )

    def qemu_for(self, arch: str) -> str | None:
        """Binario de QEMU para ``arch`` (cae al de x86_64 si falta el mapa)."""
        if arch in self.qemu_by_arch:
            return self.qemu_by_arch[arch]
        return self.qemu_path if arch == models.DEFAULT_ARCH else None

    def display_for(self, arch: str) -> core.DisplaySupport | None:
        """Capacidad de vídeo del binario de ``arch``."""
        if arch in self.display_by_arch:
            return self.display_by_arch[arch]
        return self.display if arch == models.DEFAULT_ARCH else None

    @property
    def effective_ram_max_mb(self) -> int:
        """RAM máxima usable; cae a un valor seguro si la lectura falló."""
        value = self.ram_max_mb
        if isinstance(value, int) and value >= models.MIN_RAM_MB:
            return value
        return DEFAULT_RAM_MAX_MB

    @property
    def effective_cores_max(self) -> int:
        """CPUs lógicas usables; cae a 1 si el dato no es válido."""
        value = self.cores_max
        if isinstance(value, int) and value >= 1:
            return value
        return 1

    @property
    def resources_degraded(self) -> bool:
        return (
            self.ram_error is not None
            or self.effective_ram_max_mb != self.ram_max_mb
            or self.effective_cores_max != self.cores_max
        )


def load_host_info() -> HostInfo:
    """Lee las capacidades reales; nunca impide abrir la ventana."""
    ram_max = 4096
    ram_error: str | None = None
    try:
        ram_max = core.get_ram_max()
    except core.VibecBoxError as exc:
        ram_error = str(exc)

    qemu = core.describe_binary(core.QEMU_SYSTEM)
    qemu_img = core.describe_binary(core.QEMU_IMG)
    display = core.display_backends(qemu.path) if qemu.path else None

    qemu_by_arch: dict[str, str | None] = {}
    display_by_arch: dict[str, core.DisplaySupport | None] = {}
    for arch in models.ARCHES:
        if arch == models.DEFAULT_ARCH:
            qemu_by_arch[arch] = qemu.path
            display_by_arch[arch] = display
            continue
        path = core.resolve_binary(core.qemu_binary_for(arch))
        qemu_by_arch[arch] = path
        display_by_arch[arch] = core.display_backends(path) if path else None

    return HostInfo(
        ram_max_mb=ram_max,
        cores_max=core.get_cores_max(),
        kvm_ok=core.check_kvm(),
        qemu_path=qemu.path,
        qemu_version=qemu.version,
        img_version=qemu_img.version,
        display=display,
        ram_error=ram_error,
        qemu_by_arch=qemu_by_arch,
        display_by_arch=display_by_arch,
    )


# --------------------------------------------------------------------------- #
# Iconos
# --------------------------------------------------------------------------- #
def state_icon(state: models.VMState) -> QIcon:
    size = 12
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(STATE_COLORS[state]))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pixmap)


def standard_icon(widget: QWidget, pixmap: QStyle.StandardPixmap) -> QIcon:
    return widget.style().standardIcon(pixmap)


def _format_size(size_bytes: int) -> str:
    """Tamaño legible (GiB/MiB) para listar dispositivos de bloque."""
    value = float(size_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size_bytes} B"


# --------------------------------------------------------------------------- #
# Asistente de creación / edición
# --------------------------------------------------------------------------- #
class NamePage(QWizardPage):
    def __init__(self, wizard: "VMWizard") -> None:
        super().__init__()
        self._wizard = wizard
        self.setTitle(self.tr("Nombre e instalación"))
        self.setSubTitle(
            self.tr(
                "Identifica la máquina y, si quieres, elige una ISO de arranque."
            )
        )

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(self.tr("p. ej. Ubuntu 24.04"))
        self.name_edit.setMaxLength(models.MAX_NAME_LENGTH)
        self.name_edit.textChanged.connect(self._refresh)

        self.templates = templates_mod.load_templates()
        self.template_combo = QComboBox()
        self.template_combo.addItem(self.tr("Ninguna (configurar a mano)"), "")
        for template in self.templates:
            self.template_combo.addItem(template.name, template.id)
        self.template_note = QLabel(
            self.tr(
                "Elige una plantilla para rellenar los valores de un SO conocido "
                "(Windows 3.x, 95, 98 o las tuyas)."
            )
        )
        self.template_note.setWordWrap(True)
        self.template_note.setObjectName("EmptyLabel")
        self.template_combo.currentIndexChanged.connect(self._template_changed)

        self.iso_edit = QLineEdit()
        self.iso_edit.setPlaceholderText(
            self.tr("Sin ISO (arranque desde disco)")
        )
        self.iso_edit.textChanged.connect(self._refresh)

        browse = QPushButton(self.tr("Examinar…"))
        browse.clicked.connect(self._pick_iso)
        clear = QPushButton(self.tr("Quitar"))
        clear.clicked.connect(self.iso_edit.clear)

        iso_row = QHBoxLayout()
        iso_row.addWidget(self.iso_edit, 1)
        iso_row.addWidget(browse)
        iso_row.addWidget(clear)

        self.floppy_edit = QLineEdit()
        self.floppy_edit.setPlaceholderText(
            self.tr("Sin disquete (imagen .img de 1,44 MB opcional)")
        )
        self.floppy_edit.textChanged.connect(self._refresh)
        floppy_browse = QPushButton(self.tr("Examinar…"))
        floppy_browse.clicked.connect(self._pick_floppy)
        floppy_clear = QPushButton(self.tr("Quitar"))
        floppy_clear.clicked.connect(self.floppy_edit.clear)
        floppy_row = QHBoxLayout()
        floppy_row.addWidget(self.floppy_edit, 1)
        floppy_row.addWidget(floppy_browse)
        floppy_row.addWidget(floppy_clear)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setObjectName("EmptyLabel")

        layout = QFormLayout(self)
        layout.addRow(self.tr("Nombre:"), self.name_edit)
        layout.addRow(self.tr("Plantilla:"), self.template_combo)
        layout.addRow(self.template_note)
        layout.addRow(self.tr("Imagen ISO:"), iso_row)
        layout.addRow(self.tr("Imagen de disquete:"), floppy_row)
        layout.addRow(self.hint)
        self._refresh()

    def current_template(self) -> templates_mod.Template | None:
        template_id = str(self.template_combo.currentData() or "")
        for template in self.templates:
            if template.id == template_id:
                return template
        return None

    def _template_changed(self, _index: int) -> None:
        template = self.current_template()
        if template is None:
            self.template_note.setText(self.tr("Configuración manual."))
        else:
            self.template_note.setText(
                f"{template.description}\n{template.limits_text()}"
            )
        self._wizard.apply_template(template)

    def _pick_iso(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Seleccionar imagen ISO"),
            str(Path.home()),
            self.tr("Imágenes ISO (*.iso);;Todos los ficheros (*)"),
        )
        if path:
            self.iso_edit.setText(path)

    def _pick_floppy(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Seleccionar imagen de disquete"),
            str(Path.home()),
            self.tr("Imágenes de disquete (*.img);;Todos los ficheros (*)"),
        )
        if path:
            self.floppy_edit.setText(path)

    def initializePage(self) -> None:
        if not self.name_edit.text():
            self.name_edit.setText(
                self.tr("VM {number}").format(
                    number=len(self._wizard.store.list()) + 1
                )
            )
            self.name_edit.selectAll()
        self._refresh()

    def _validation_errors(self) -> list[str]:
        names = self._wizard.store.names(exclude_id=self._wizard.existing_id)
        errors = models.name_errors(
            self.name_edit.text(), existing_names=names
        )
        errors.extend(
            models.iso_path_errors(
                self.iso_edit.text().strip() or None, check_paths=True
            )
        )
        errors.extend(
            models.floppy_path_errors(
                self.floppy_edit.text().strip() or None, check_paths=True
            )
        )
        return errors

    def _refresh(self) -> None:
        """Actualiza el hint y notifica al asistente; no valida por sí solo."""
        errors = self._validation_errors()
        self.hint.setText(
            "\n".join(errors)
            if errors
            else self.tr(
                "La ISO es opcional: también puedes arrancar desde el disco "
                "o desde un disquete de 1,44 MB."
            )
        )
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        return not self._validation_errors()

    def validatePage(self) -> bool:
        errors = self._validation_errors()
        if errors:
            QMessageBox.warning(
                self, self.tr("Nombre no válido"), "\n• ".join(errors)
            )
            return False
        return True


class ResourcesPage(QWizardPage):
    def __init__(self, wizard: "VMWizard") -> None:
        super().__init__()
        self._wizard = wizard
        self.setTitle(self.tr("Memoria y procesadores"))
        self.setSubTitle(
            self.tr("Ajusta los recursos según las capacidades reales del host.")
        )

        host = wizard.host
        ram_max = host.effective_ram_max_mb
        cores_max = host.effective_cores_max

        self.ram_spin = QSpinBox()
        self.ram_spin.setRange(models.MIN_RAM_MB, ram_max)
        self.ram_spin.setSingleStep(256)
        self.ram_spin.setSuffix(self.tr(" MB"))
        self.ram_spin.setValue(min(2048, ram_max))

        self.cpu_spin = QSpinBox()
        self.cpu_spin.setRange(1, cores_max)
        self.cpu_spin.setValue(min(2, cores_max))
        self.cpu_spin.setSuffix(self.tr(" vCPU"))

        self.cpu_model = QComboBox()
        self.cpu_model.addItem(
            self.tr("Automática (host con KVM o max con TCG)"), "auto"
        )
        for value, label in (
            ("486", self.tr("486 (clásica, TCG)")),
            ("pentium", self.tr("Pentium (clásica, TCG)")),
            ("pentium2", self.tr("Pentium II (TCG)")),
            ("pentium3", self.tr("Pentium III (TCG)")),
            (
                "qemu32",
                self.tr("qemu32 (Pentium Pro genérico, TCG)"),
            ),
        ):
            self.cpu_model.addItem(label, value)

        self.ram_range = QLabel(
            self.tr("Disponible en el host: {ram} MB ({gib:.1f} GiB).").format(
                ram=ram_max, gib=ram_max / 1024
            )
        )
        self.cpu_range = QLabel(
            self.tr("Hilos lógicos del host: {cores}.").format(cores=cores_max)
        )
        for label in (self.ram_range, self.cpu_range):
            label.setObjectName("EmptyLabel")

        self.warning: QLabel | None = None
        if host.resources_degraded:
            notices: list[str] = []
            if host.ram_error:
                notices.append(
                    self.tr(
                        "RAM: {error} Se asumen {ram} MB."
                    ).format(error=host.ram_error, ram=ram_max)
                )
            elif ram_max != host.ram_max_mb:
                notices.append(
                    self.tr(
                        "RAM del host no válida ({value}); se asumen {ram} MB."
                    ).format(value=host.ram_max_mb, ram=ram_max)
                )
            if cores_max != host.cores_max:
                notices.append(
                    self.tr(
                        "CPUs del host no válidas ({value}); se asume {cores}."
                    ).format(value=host.cores_max, cores=cores_max)
                )
            self.warning = QLabel("\n".join(notices))
            self.warning.setWordWrap(True)
            self.warning.setStyleSheet("color: #c0392b; font-weight: 600;")

        layout = QFormLayout(self)
        layout.addRow(self.tr("Memoria RAM:"), self.ram_spin)
        layout.addRow(self.ram_range)
        layout.addRow(self.tr("Procesadores:"), self.cpu_spin)
        layout.addRow(self.cpu_range)
        layout.addRow(self.tr("CPU:"), self.cpu_model)
        if self.warning is not None:
            layout.addRow(self.warning)

    def set_limits(self, ram_min: int, ram_max: int, vcpus_max: int) -> None:
        """Ajusta los rangos de RAM y vCPU (plantilla o host)."""
        self.ram_spin.setRange(ram_min, max(ram_min, ram_max))
        self.cpu_spin.setRange(1, max(1, vcpus_max))

    def isComplete(self) -> bool:
        return True


class StoragePage(QWizardPage):
    def __init__(self, wizard: "VMWizard") -> None:
        super().__init__()
        self._wizard = wizard
        self.setTitle(self.tr("Disco virtual"))
        self.setSubTitle(
            self.tr(
                "Se creará un disco qcow2 la primera vez que arranques la VM."
            )
        )

        self.disk_spin = QSpinBox()
        self.disk_spin.setRange(models.MIN_DISK_GB, models.MAX_DISK_GB)
        self.disk_spin.setSuffix(self.tr(" GB"))
        self.disk_spin.setValue(20)
        self.disk_spin.valueChanged.connect(self._update_path)

        self.bus_combo = QComboBox()
        self.bus_combo.addItem(self.tr("VirtIO (recomendado)"), "virtio")
        self.bus_combo.addItem(self.tr("IDE (SO clásicos)"), "ide")
        self.bus_combo.addItem(self.tr("SCSI (virtio-scsi)"), "scsi")
        self.bus_combo.addItem(self.tr("NVMe (SO modernos)"), "nvme")

        self.path_label = QLabel()
        self.path_label.setWordWrap(True)
        self.path_label.setObjectName("ValueLabel")
        self.path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        layout = QFormLayout(self)
        layout.addRow(self.tr("Tamaño:"), self.disk_spin)
        layout.addRow(self.tr("Bus:"), self.bus_combo)
        layout.addRow(self.tr("Fichero:"), self.path_label)

    def set_limits(self, disk_min: int, disk_max: int) -> None:
        """Ajusta el rango de tamaño de disco (plantilla o host)."""
        self.disk_spin.setRange(disk_min, max(disk_min, disk_max))

    def initializePage(self) -> None:
        self._update_path()

    def _update_path(self) -> None:
        preview = models.VMConfig(
            name=self._wizard.current_name(),
            id=self._wizard.existing_id or "preview0000",
        )
        self.path_label.setText(str(preview.default_disk_path()))

    def isComplete(self) -> bool:
        return True


class ConnectionPage(QWizardPage):
    def __init__(self, wizard: "VMWizard") -> None:
        super().__init__()
        self._wizard = wizard
        self.setTitle(self.tr("Red, vídeo y arranque"))
        self.setSubTitle(
            self.tr("Valores VirtIO recomendados para el mejor rendimiento.")
        )

        self.arch = QComboBox()
        for arch in models.ARCHES:
            label = (
                arch
                if arch == models.DEFAULT_ARCH
                else self.tr("{arch} (emulada, TCG)").format(arch=arch)
            )
            self.arch.addItem(label, arch)

        self.arch_note = QLabel(
            self.tr(
                "Solo la arquitectura del host ({host}) puede usar KVM; las "
                "demás se emulan con TCG (más lentas)."
            ).format(host=core.host_arch() or self.tr("desconocida"))
        )
        self.arch_note.setObjectName("EmptyLabel")
        self.arch_note.setWordWrap(True)

        self.network = QComboBox()
        self.network.addItem(self.tr("NAT (modo usuario)"), "user")
        self.network.addItem(
            self.tr("Puente (bridge, requiere configuración)"), "bridge"
        )
        self.network.addItem(self.tr("Sin red"), "none")

        self.video = QComboBox()
        self.boot = QComboBox()
        self.boot.addItem(self.tr("Disco duro"), "disk")
        self.boot.addItem(self.tr("CD/ISO"), "cdrom")
        self.boot.addItem(self.tr("Red (PXE)"), "network")
        self.boot.addItem(self.tr("Disquete"), "floppy")

        self.machine = QComboBox()

        self.nic = QComboBox()
        for value, label in (
            ("virtio-net", self.tr("virtio-net (recomendado)")),
            ("e1000", self.tr("e1000 (Intel)")),
            ("rtl8139", self.tr("rtl8139 (Realtek, SO antiguos)")),
            ("ne2k_pci", self.tr("ne2k_pci (NE2000, SO antiguos)")),
        ):
            self.nic.addItem(label, value)

        self.sound = QComboBox()
        for value, label in (
            ("none", self.tr("Sin audio")),
            ("ac97", self.tr("AC97 (Intel 82801AA)")),
            ("hda", self.tr("Intel HD Audio (HDA)")),
            ("es1370", self.tr("ENSONIQ ES1370")),
            ("sb16", self.tr("Sound Blaster 16 (ISA, Windows 3.x/9x)")),
        ):
            self.sound.addItem(label, value)

        self.acpi_chk = QCheckBox(self.tr("ACPI"))
        self.acpi_chk.setChecked(True)
        self.usb_tablet_chk = QCheckBox(
            self.tr("Tablet USB (ratón absoluto)")
        )
        self.usb_tablet_chk.setChecked(True)
        self.rtc_chk = QCheckBox(
            self.tr("Reloj en hora local (Windows clásico)")
        )

        self.arch.currentIndexChanged.connect(self._refresh_video)
        self.arch.currentIndexChanged.connect(self._refresh_machine)
        self._refresh_machine()
        self._refresh_video()

        layout = QFormLayout(self)
        layout.addRow(self.tr("Arquitectura:"), self.arch)
        layout.addRow(self.arch_note)
        layout.addRow(self.tr("Tipo de máquina:"), self.machine)
        layout.addRow(self.tr("Red:"), self.network)
        layout.addRow(self.tr("Tarjeta de red:"), self.nic)
        layout.addRow(self.tr("Audio:"), self.sound)
        layout.addRow(self.tr("Vídeo:"), self.video)
        layout.addRow(self.tr("Arranque:"), self.boot)
        layout.addRow(self.acpi_chk)
        layout.addRow(self.usb_tablet_chk)
        layout.addRow(self.rtc_chk)

    def _refresh_machine(self) -> None:
        """Ofrece solo las máquinas que la arquitectura elegida admite."""
        arch = str(self.arch.currentData())
        previous = self.machine.currentData()
        labels = {
            "q35": self.tr("q35 (moderna, ICH9)"),
            "pc": self.tr("pc (i440FX, para SO clásicos)"),
            "virt": self.tr("virt"),
        }
        self.machine.blockSignals(True)
        self.machine.clear()
        self.machine.addItem(self.tr("Automática (recomendada)"), "auto")
        for machine in models.MACHINES_BY_ARCH.get(arch, ()):
            self.machine.addItem(labels.get(machine, machine), machine)
        index = self.machine.findData(previous) if previous else -1
        self.machine.setCurrentIndex(max(0, index))
        self.machine.blockSignals(False)

    def _refresh_video(self) -> None:
        """Ofrece solo los modelos de vídeo que la arquitectura elegida admite."""
        arch = str(self.arch.currentData())
        previous = self.video.currentData()
        labels = {
            "virtio-vga": self.tr("virtio-vga (recomendado)"),
            "virtio-gpu": self.tr("virtio-gpu"),
            "std": self.tr("VGA estándar"),
            "cirrus": self.tr("Cirrus VGA (clásico)"),
            "vmware": self.tr("VMware SVGA"),
        }
        self.video.blockSignals(True)
        self.video.clear()
        for model in models.VIDEO_MODELS_BY_ARCH.get(arch, ()):
            self.video.addItem(labels[model], model)
        index = self.video.findData(previous) if previous else -1
        if index < 0:
            index = self.video.findData(models.default_video_for(arch))
        self.video.setCurrentIndex(max(0, index))
        self.video.blockSignals(False)

    def isComplete(self) -> bool:
        return True


class VMWizard(QWizard):
    """Asistente de creación o edición; devuelve ``result_config``."""

    def __init__(
        self,
        store: models.VMStore,
        host: HostInfo,
        parent: QWidget | None = None,
        existing: models.VMConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.host = host
        self.existing = existing
        self.existing_id = existing.id if existing else None
        self.result_config: models.VMConfig | None = None

        self.setWindowTitle(
            self.tr("Editar máquina virtual")
            if existing
            else self.tr("Nueva máquina virtual")
        )
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.resize(640, 460)

        self.name_page = NamePage(self)
        self.resources_page = ResourcesPage(self)
        self.storage_page = StoragePage(self)
        self.connection_page = ConnectionPage(self)

        for page in (
            self.name_page,
            self.resources_page,
            self.storage_page,
            self.connection_page,
        ):
            self.addPage(page)

        self.setButtonText(
            QWizard.WizardButton.FinishButton, self.tr("Guardar")
        )
        self.setButtonText(
            QWizard.WizardButton.NextButton, self.tr("Siguiente")
        )
        self.setButtonText(QWizard.WizardButton.BackButton, self.tr("Atrás"))
        self.setButtonText(
            QWizard.WizardButton.CancelButton, self.tr("Cancelar")
        )

        if existing is not None:
            self._load(existing)

    def _set_limits(
        self, template: templates_mod.Template | None
    ) -> None:
        host_ram = self.host.effective_ram_max_mb
        host_cores = self.host.effective_cores_max
        if template is None:
            self.resources_page.set_limits(
                models.MIN_RAM_MB, host_ram, host_cores
            )
            self.storage_page.set_limits(
                models.MIN_DISK_GB, models.MAX_DISK_GB
            )
            return
        ram_lo = max(models.MIN_RAM_MB, template.ram_min_mb)
        ram_hi = (
            min(host_ram, template.ram_max_mb)
            if template.ram_max_mb
            else host_ram
        )
        vcpus_max = (
            min(host_cores, template.vcpus_max)
            if template.vcpus_max
            else host_cores
        )
        self.resources_page.set_limits(ram_lo, ram_hi, vcpus_max)
        disk_lo = max(models.MIN_DISK_GB, template.disk_min_gb)
        disk_hi = (
            template.disk_max_gb
            if template.disk_max_gb
            else models.MAX_DISK_GB
        )
        self.storage_page.set_limits(disk_lo, disk_hi)

    def apply_template(self, template: templates_mod.Template | None) -> None:
        """Rellena el asistente con los valores de una plantilla."""
        self._set_limits(template)
        if template is None:
            return
        config = template.build_config(name=self.current_name())
        if config.floppy_path:
            self.name_page.floppy_edit.setText(config.floppy_path)
        resources = self.resources_page
        storage = self.storage_page
        conn = self.connection_page
        resources.ram_spin.setValue(
            max(
                resources.ram_spin.minimum(),
                min(config.ram_mb, resources.ram_spin.maximum()),
            )
        )
        resources.cpu_spin.setValue(
            max(
                1,
                min(config.vcpus, resources.cpu_spin.maximum()),
            )
        )
        self._select(resources.cpu_model, config.cpu)
        storage.disk_spin.setValue(
            max(
                storage.disk_spin.minimum(),
                min(config.disk_gb, storage.disk_spin.maximum()),
            )
        )
        self._select(storage.bus_combo, config.disk_bus)
        self._select(conn.arch, config.arch)
        conn._refresh_machine()
        conn._refresh_video()
        self._select(conn.machine, config.machine)
        self._select(conn.network, config.network)
        self._select(conn.nic, config.nic)
        self._select(conn.sound, config.sound)
        self._select(conn.video, config.video)
        self._select(conn.boot, config.boot_order)
        conn.acpi_chk.setChecked(config.acpi)
        conn.usb_tablet_chk.setChecked(config.usb_tablet)
        conn.rtc_chk.setChecked(config.rtc_localtime)

    def _load(self, vm: models.VMConfig) -> None:
        template = templates_mod.get_template(vm.template)
        self._set_limits(template)
        self.name_page.name_edit.setText(vm.name)
        self.name_page.iso_edit.setText(vm.iso_path or "")
        self.name_page.floppy_edit.setText(vm.floppy_path or "")
        self.name_page.template_combo.blockSignals(True)
        self._select(
            self.name_page.template_combo, vm.template or ""
        )
        self.name_page.template_combo.blockSignals(False)
        self.resources_page.ram_spin.setValue(
            max(
                self.resources_page.ram_spin.minimum(),
                min(vm.ram_mb, self.resources_page.ram_spin.maximum()),
            )
        )
        self.resources_page.cpu_spin.setValue(
            max(
                1,
                min(vm.vcpus, self.resources_page.cpu_spin.maximum()),
            )
        )
        self._select(self.resources_page.cpu_model, vm.cpu)
        self.storage_page.disk_spin.setValue(
            max(
                self.storage_page.disk_spin.minimum(),
                min(vm.disk_gb, self.storage_page.disk_spin.maximum()),
            )
        )
        self._select(self.storage_page.bus_combo, vm.disk_bus)
        self._select(self.connection_page.arch, vm.arch)
        self.connection_page._refresh_machine()
        self.connection_page._refresh_video()
        self._select(
            self.connection_page.machine, vm.machine or "auto"
        )
        self._select(self.connection_page.network, vm.network)
        self._select(self.connection_page.nic, vm.nic)
        self._select(self.connection_page.sound, vm.sound)
        self._select(self.connection_page.video, vm.video)
        self._select(self.connection_page.boot, vm.boot_order)
        self.connection_page.acpi_chk.setChecked(vm.acpi)
        self.connection_page.usb_tablet_chk.setChecked(vm.usb_tablet)
        self.connection_page.rtc_chk.setChecked(vm.rtc_localtime)

    @staticmethod
    def _select(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def current_name(self) -> str:
        return self.name_page.name_edit.text().strip() or "vm"

    def _build_config(self) -> models.VMConfig:
        base = self.existing.copy_with() if self.existing else models.VMConfig(name="vm")
        iso = self.name_page.iso_edit.text().strip() or None
        floppy = self.name_page.floppy_edit.text().strip() or None
        name = self.current_name()

        disk_path = base.disk_path
        if not disk_path:
            preview = models.VMConfig(name=name, id=base.id)
            disk_path = str(preview.default_disk_path())

        return base.copy_with(
            name=name,
            ram_mb=self.resources_page.ram_spin.value(),
            vcpus=self.resources_page.cpu_spin.value(),
            disk_gb=self.storage_page.disk_spin.value(),
            disk_path=disk_path,
            iso_path=iso,
            floppy_path=floppy,
            arch=str(self.connection_page.arch.currentData()),
            machine=str(self.connection_page.machine.currentData()),
            network=str(self.connection_page.network.currentData()),
            nic=str(self.connection_page.nic.currentData()),
            sound=str(self.connection_page.sound.currentData()),
            disk_bus=str(self.storage_page.bus_combo.currentData()),
            cpu=str(self.resources_page.cpu_model.currentData()),
            acpi=self.connection_page.acpi_chk.isChecked(),
            usb_tablet=self.connection_page.usb_tablet_chk.isChecked(),
            rtc_localtime=self.connection_page.rtc_chk.isChecked(),
            template=str(self.name_page.template_combo.currentData() or ""),
            video=str(self.connection_page.video.currentData()),
            boot_order=str(self.connection_page.boot.currentData()),
        )

    def accept(self) -> None:
        config = self._build_config()
        errors = config.validate(
            ram_max_mb=self.host.effective_ram_max_mb,
            cores_max=self.host.effective_cores_max,
            existing_names=self.store.names(exclude_id=self.existing_id),
            check_paths=True,
        )
        if errors:
            QMessageBox.warning(
                self,
                self.tr("Configuración no válida"),
                "\n• ".join(errors),
            )
            return
        self.store.save(config)
        self.result_config = config
        super().accept()


# --------------------------------------------------------------------------- #
# Configuración con pestañas (VMs existentes, estilo VirtualBox)
# --------------------------------------------------------------------------- #
class VMSettingsDialog(QDialog):
    """Ventana con pestañas para configurar una VM ya creada."""

    def __init__(
        self,
        store: models.VMStore,
        host: HostInfo,
        parent: QWidget | None = None,
        existing: models.VMConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.host = host
        self.existing = existing or models.VMConfig(name="VM nueva")
        self.result_config: models.VMConfig | None = None

        self.setWindowTitle(
            self.tr("Configuración — {name}").format(name=self.existing.name)
        )
        self.resize(660, 540)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_general_tab(), self.tr("General"))
        self.tabs.addTab(self._build_system_tab(), self.tr("Sistema"))
        self.tabs.addTab(self._build_storage_tab(), self.tr("Almacenamiento"))
        self.tabs.addTab(self._build_audio_tab(), self.tr("Audio"))
        self.tabs.addTab(self._build_network_tab(), self.tr("Red"))
        self.tabs.addTab(self._build_display_tab(), self.tr("Pantalla"))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            self.tr("Guardar")
        )
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            self.tr("Cancelar")
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.buttons = buttons

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(buttons)

        self._apply_template_limits()
        self._load(self.existing)

    def _apply_template_limits(self) -> None:
        """Ajusta los rangos de la ventana a la plantilla de la VM."""
        template = templates_mod.get_template(self.existing.template)
        host_ram = self.host.effective_ram_max_mb
        host_cores = self.host.effective_cores_max
        if template is None:
            self.template_label.setText(self.tr("Configuración manual"))
            self.ram_spin.setRange(models.MIN_RAM_MB, host_ram)
            self.cpu_spin.setRange(1, host_cores)
            self.disk_spin.setRange(models.MIN_DISK_GB, models.MAX_DISK_GB)
            return
        self.template_label.setText(
            f"{template.name} · {template.limits_text()}"
        )
        ram_lo = max(models.MIN_RAM_MB, template.ram_min_mb)
        ram_hi = (
            min(host_ram, template.ram_max_mb)
            if template.ram_max_mb
            else host_ram
        )
        self.ram_spin.setRange(ram_lo, max(ram_lo, ram_hi))
        vcpus_max = (
            min(host_cores, template.vcpus_max)
            if template.vcpus_max
            else host_cores
        )
        self.cpu_spin.setRange(1, max(1, vcpus_max))
        disk_lo = max(models.MIN_DISK_GB, template.disk_min_gb)
        disk_hi = (
            template.disk_max_gb
            if template.disk_max_gb
            else models.MAX_DISK_GB
        )
        self.disk_spin.setRange(disk_lo, max(disk_lo, disk_hi))

    # -- pestañas ---------------------------------------------------------- #
    def _build_general_tab(self) -> QWidget:
        tab = QWidget()
        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(models.MAX_NAME_LENGTH)

        self.iso_edit = QLineEdit()
        self.iso_edit.setPlaceholderText(
            self.tr("Sin ISO (arranque desde disco)")
        )
        browse = QPushButton(self.tr("Examinar…"))
        browse.clicked.connect(self._pick_iso)
        clear = QPushButton(self.tr("Quitar"))
        clear.clicked.connect(self.iso_edit.clear)
        iso_row = QHBoxLayout()
        iso_row.addWidget(self.iso_edit, 1)
        iso_row.addWidget(browse)
        iso_row.addWidget(clear)

        self.floppy_edit = QLineEdit()
        self.floppy_edit.setPlaceholderText(
            self.tr("Sin disquete (imagen .img de 1,44 MB opcional)")
        )
        floppy_browse = QPushButton(self.tr("Examinar…"))
        floppy_browse.clicked.connect(self._pick_floppy)
        floppy_clear = QPushButton(self.tr("Quitar"))
        floppy_clear.clicked.connect(self.floppy_edit.clear)
        floppy_row = QHBoxLayout()
        floppy_row.addWidget(self.floppy_edit, 1)
        floppy_row.addWidget(floppy_browse)
        floppy_row.addWidget(floppy_clear)

        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setFixedHeight(80)
        self.notes_edit.setPlaceholderText(self.tr("Notas opcionales"))

        self.template_label = QLabel("—")
        self.template_label.setWordWrap(True)
        self.template_label.setObjectName("EmptyLabel")

        layout = QFormLayout(tab)
        layout.addRow(self.tr("Nombre:"), self.name_edit)
        layout.addRow(self.tr("Plantilla:"), self.template_label)
        layout.addRow(self.tr("Imagen ISO:"), iso_row)
        layout.addRow(self.tr("Imagen de disquete:"), floppy_row)
        layout.addRow(self.tr("Notas:"), self.notes_edit)
        return tab

    def _build_system_tab(self) -> QWidget:
        tab = QWidget()
        ram_max = self.host.effective_ram_max_mb
        cores_max = self.host.effective_cores_max

        self.ram_spin = QSpinBox()
        self.ram_spin.setRange(models.MIN_RAM_MB, ram_max)
        self.ram_spin.setSingleStep(256)
        self.ram_spin.setSuffix(self.tr(" MB"))

        self.cpu_spin = QSpinBox()
        self.cpu_spin.setRange(1, cores_max)
        self.cpu_spin.setSuffix(self.tr(" vCPU"))

        self.cpu_combo = QComboBox()
        self.cpu_combo.addItem(
            self.tr("Automática (host con KVM o max con TCG)"), "auto"
        )
        for value, label in (
            ("486", self.tr("486 (clásica, TCG)")),
            ("pentium", self.tr("Pentium (clásica, TCG)")),
            ("pentium2", self.tr("Pentium II (TCG)")),
            ("pentium3", self.tr("Pentium III (TCG)")),
            (
                "qemu32",
                self.tr("qemu32 (Pentium Pro genérico, TCG)"),
            ),
        ):
            self.cpu_combo.addItem(label, value)

        self.arch_combo = QComboBox()
        for arch in models.ARCHES:
            label = (
                arch
                if arch == models.DEFAULT_ARCH
                else self.tr("{arch} (emulada, TCG)").format(arch=arch)
            )
            self.arch_combo.addItem(label, arch)
        self.arch_combo.currentIndexChanged.connect(self._refresh_machine)
        self.arch_combo.currentIndexChanged.connect(self._refresh_video)

        self.machine_combo = QComboBox()
        self._refresh_machine()

        self.boot_combo = QComboBox()
        self.boot_combo.addItem(self.tr("Disco duro"), "disk")
        self.boot_combo.addItem(self.tr("CD/ISO"), "cdrom")
        self.boot_combo.addItem(self.tr("Red (PXE)"), "network")
        self.boot_combo.addItem(self.tr("Disquete"), "floppy")

        self.acpi_cb = QCheckBox(self.tr("ACPI"))
        self.usb_tablet_cb = QCheckBox(
            self.tr("Tablet USB (ratón absoluto)")
        )
        self.rtc_cb = QCheckBox(
            self.tr("Reloj en hora local (Windows clásico)")
        )

        note = QLabel(
            self.tr(
                "pc (i440FX) añade buses ISA clásicos (p. ej. Sound Blaster 16 "
                "para Windows 3.x/9x). Una CPU clásica usa TCG (más lento)."
            )
        )
        note.setWordWrap(True)
        note.setObjectName("EmptyLabel")

        layout = QFormLayout(tab)
        layout.addRow(self.tr("Memoria RAM:"), self.ram_spin)
        layout.addRow(self.tr("Procesadores:"), self.cpu_spin)
        layout.addRow(self.tr("CPU:"), self.cpu_combo)
        layout.addRow(self.tr("Arquitectura:"), self.arch_combo)
        layout.addRow(self.tr("Tipo de máquina:"), self.machine_combo)
        layout.addRow(self.tr("Arranque:"), self.boot_combo)
        layout.addRow(self.acpi_cb)
        layout.addRow(self.usb_tablet_cb)
        layout.addRow(self.rtc_cb)
        layout.addRow(note)
        return tab

    def _build_storage_tab(self) -> QWidget:
        tab = QWidget()
        self.disk_path_edit = QLineEdit()
        self.disk_path_edit.textChanged.connect(self._update_disk_state)
        browse = QPushButton(self.tr("Examinar…"))
        browse.clicked.connect(self._pick_disk)
        path_row = QHBoxLayout()
        path_row.addWidget(self.disk_path_edit, 1)
        path_row.addWidget(browse)

        self.disk_spin = QSpinBox()
        self.disk_spin.setRange(models.MIN_DISK_GB, models.MAX_DISK_GB)
        self.disk_spin.setSuffix(self.tr(" GB"))

        self.disk_bus_combo = QComboBox()
        self.disk_bus_combo.addItem(
            self.tr("VirtIO (recomendado)"), "virtio"
        )
        self.disk_bus_combo.addItem(self.tr("IDE (SO clásicos)"), "ide")
        self.disk_bus_combo.addItem(self.tr("SCSI (virtio-scsi)"), "scsi")
        self.disk_bus_combo.addItem(
            self.tr("NVMe (SO modernos)"), "nvme"
        )

        self.disk_hint = QLabel()
        self.disk_hint.setWordWrap(True)
        self.disk_hint.setObjectName("EmptyLabel")

        layout = QFormLayout(tab)
        layout.addRow(self.tr("Fichero de disco:"), path_row)
        layout.addRow(self.tr("Tamaño:"), self.disk_spin)
        layout.addRow(self.tr("Bus:"), self.disk_bus_combo)
        layout.addRow(self.disk_hint)
        return tab

    def _build_audio_tab(self) -> QWidget:
        tab = QWidget()
        self.sound_combo = QComboBox()
        for value, label in (
            ("none", self.tr("Sin audio")),
            ("ac97", self.tr("AC97 (Intel 82801AA)")),
            ("hda", self.tr("Intel HD Audio (HDA)")),
            ("es1370", self.tr("ENSONIQ ES1370")),
            (
                "sb16",
                self.tr("Sound Blaster 16 (ISA, Windows 3.x/9x)"),
            ),
        ):
            self.sound_combo.addItem(label, value)
        self.sound_combo.currentIndexChanged.connect(self._refresh_sound_hint)

        self.audio_driver_combo = QComboBox()
        for value, label in (
            ("", self.tr("Automática (según el host)")),
            ("none", self.tr("Sin salida al host (none)")),
            ("pipewire", "PipeWire"),
            ("alsa", "ALSA"),
            ("sdl", "SDL"),
            ("oss", "OSS"),
            ("jack", "JACK"),
            ("dbus", "DBus"),
        ):
            self.audio_driver_combo.addItem(label, value)

        self.sound_hint = QLabel()
        self.sound_hint.setWordWrap(True)
        self.sound_hint.setObjectName("EmptyLabel")

        layout = QFormLayout(tab)
        layout.addRow(self.tr("Tarjeta de sonido:"), self.sound_combo)
        layout.addRow(self.tr("Salida de audio:"), self.audio_driver_combo)
        layout.addRow(self.sound_hint)
        return tab

    def _build_network_tab(self) -> QWidget:
        tab = QWidget()
        self.network_combo = QComboBox()
        self.network_combo.addItem(self.tr("NAT (modo usuario)"), "user")
        self.network_combo.addItem(
            self.tr("Adaptador puente (misma red que el host)"), "bridge"
        )
        self.network_combo.addItem(self.tr("Sin red"), "none")
        self.network_combo.currentIndexChanged.connect(self._refresh_network)

        self.bridge_combo = QComboBox()
        self.bridge_combo.setEditable(True)
        try:
            bridges = qemu.list_bridges()
        except OSError:
            bridges = []
        for bridge in bridges:
            self.bridge_combo.addItem(bridge)
        if not bridges:
            self.bridge_combo.addItem(qemu.NETWORK_BRIDGE)

        self.ssh_port_spin = QSpinBox()
        self.ssh_port_spin.setRange(0, 65535)
        self.ssh_port_spin.setSpecialValueText(self.tr("Desactivado"))
        self.ssh_port_spin.valueChanged.connect(self._refresh_network)

        self.nic_combo = QComboBox()
        for value, label in (
            ("virtio-net", self.tr("virtio-net (recomendado)")),
            ("e1000", self.tr("e1000 (Intel)")),
            ("rtl8139", self.tr("rtl8139 (Realtek, SO antiguos)")),
            ("ne2k_pci", self.tr("ne2k_pci (NE2000, SO antiguos)")),
        ):
            self.nic_combo.addItem(label, value)

        bridge_note = QLabel(
            self.tr(
                "Puente: la VM toma una IP del mismo rango que el host "
                "(requiere el puente creado y qemu-bridge-helper con permisos)."
            )
        )
        bridge_note.setWordWrap(True)
        bridge_note.setObjectName("EmptyLabel")

        self.network_hint = QLabel()
        self.network_hint.setWordWrap(True)
        self.network_hint.setObjectName("EmptyLabel")

        layout = QFormLayout(tab)
        layout.addRow(self.tr("Modo de red:"), self.network_combo)
        layout.addRow(self.tr("Puente:"), self.bridge_combo)
        layout.addRow(bridge_note)
        layout.addRow(self.tr("Puerto SSH en el host:"), self.ssh_port_spin)
        layout.addRow(self.tr("Tarjeta de red:"), self.nic_combo)
        layout.addRow(self.network_hint)
        return tab

    def _build_display_tab(self) -> QWidget:
        tab = QWidget()
        self.video_combo = QComboBox()
        self._refresh_video()
        layout = QFormLayout(tab)
        layout.addRow(self.tr("Modelo de vídeo:"), self.video_combo)
        return tab

    # -- carga y refresco -------------------------------------------------- #
    @staticmethod
    def _select(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _load(self, vm: models.VMConfig) -> None:
        self.name_edit.setText(vm.name)
        self.iso_edit.setText(vm.iso_path or "")
        self.floppy_edit.setText(vm.floppy_path or "")
        self.notes_edit.setPlainText(vm.notes)
        self.ram_spin.setValue(
            max(models.MIN_RAM_MB, min(vm.ram_mb, self.ram_spin.maximum()))
        )
        self.cpu_spin.setValue(
            max(1, min(vm.vcpus, self.cpu_spin.maximum()))
        )
        self._select(self.arch_combo, vm.arch)
        self._refresh_machine()
        self._refresh_video()
        self._select(self.machine_combo, vm.machine or "auto")
        self._select(self.cpu_combo, vm.cpu)
        self.acpi_cb.setChecked(vm.acpi)
        self.usb_tablet_cb.setChecked(vm.usb_tablet)
        self.rtc_cb.setChecked(vm.rtc_localtime)
        self._select(self.boot_combo, vm.boot_order)
        self._select(self.video_combo, vm.video)
        self._select(self.sound_combo, vm.sound)
        self._select(self.audio_driver_combo, vm.audio_driver)
        self._select(self.network_combo, vm.network)
        if vm.bridge_name:
            self.bridge_combo.setEditText(vm.bridge_name)
        elif self.bridge_combo.count() > 0:
            self.bridge_combo.setEditText(qemu.NETWORK_BRIDGE)
        self.ssh_port_spin.setValue(max(0, min(vm.ssh_port, 65535)))
        self._select(self.nic_combo, vm.nic)
        self.disk_path_edit.setText(str(vm.resolved_disk_path()))
        self.disk_spin.setValue(
            max(
                self.disk_spin.minimum(),
                min(vm.disk_gb, self.disk_spin.maximum()),
            )
        )
        self._select(self.disk_bus_combo, vm.disk_bus)
        self._refresh_network()
        self._refresh_sound_hint()

    def _refresh_machine(self) -> None:
        arch = str(self.arch_combo.currentData())
        previous = self.machine_combo.currentData()
        labels = {
            "q35": self.tr("q35 (moderna, ICH9)"),
            "pc": self.tr("pc (i440FX, para SO clásicos)"),
            "virt": self.tr("virt"),
        }
        self.machine_combo.blockSignals(True)
        self.machine_combo.clear()
        self.machine_combo.addItem(self.tr("Automática (recomendada)"), "auto")
        for machine in models.MACHINES_BY_ARCH.get(arch, ()):
            self.machine_combo.addItem(labels.get(machine, machine), machine)
        index = self.machine_combo.findData(previous) if previous else -1
        self.machine_combo.setCurrentIndex(max(0, index))
        self.machine_combo.blockSignals(False)

    def _refresh_video(self) -> None:
        arch = str(self.arch_combo.currentData())
        previous = self.video_combo.currentData() if hasattr(self, "video_combo") else None
        labels = {
            "virtio-vga": self.tr("virtio-vga (recomendado)"),
            "virtio-gpu": self.tr("virtio-gpu"),
            "std": self.tr("VGA estándar"),
            "cirrus": self.tr("Cirrus VGA (clásico)"),
            "vmware": self.tr("VMware SVGA"),
        }
        self.video_combo.blockSignals(True)
        self.video_combo.clear()
        for model in models.VIDEO_MODELS_BY_ARCH.get(arch, ()):
            self.video_combo.addItem(labels[model], model)
        index = self.video_combo.findData(previous) if previous else -1
        if index < 0:
            index = self.video_combo.findData(models.default_video_for(arch))
        self.video_combo.setCurrentIndex(max(0, index))
        self.video_combo.blockSignals(False)

    def _refresh_network(self) -> None:
        network = str(self.network_combo.currentData())
        self.bridge_combo.setEnabled(network == "bridge")
        self.ssh_port_spin.setEnabled(network == "user")
        self.nic_combo.setEnabled(network != "none")
        if network == "user" and self.ssh_port_spin.value() > 0:
            self.network_hint.setText(
                self.tr("Desde el host: ssh -p {port} usuario@127.0.0.1").format(
                    port=self.ssh_port_spin.value()
                )
            )
        elif network == "user":
            self.network_hint.setText(
                self.tr(
                    "NAT: la VM sale a Internet. Indica un puerto para entrar "
                    "por SSH desde el host (p. ej. 2222)."
                )
            )
        elif network == "bridge":
            self.network_hint.setText(
                self.tr(
                    "La VM comparte la red del host y obtiene una IP de tu rango."
                )
            )
        else:
            self.network_hint.setText(self.tr("Sin red."))

    def _refresh_sound_hint(self) -> None:
        sound = str(self.sound_combo.currentData())
        if sound == "sb16":
            self.sound_hint.setText(
                self.tr(
                    "Sound Blaster 16 (ISA) requiere el tipo de máquina «pc» "
                    "(i440FX) en la pestaña Sistema."
                )
            )
        elif sound == "none":
            self.sound_hint.setText(self.tr("La VM no tendrá tarjeta de sonido."))
        else:
            self.sound_hint.setText(
                self.tr(
                    "Se añade la tarjeta y la salida de audio elegida. "
                    "El invitado necesita sus controladores."
                )
            )

    def _update_disk_state(self) -> None:
        path_text = self.disk_path_edit.text().strip()
        exists = bool(path_text) and Path(path_text).expanduser().is_file()
        self.disk_spin.setEnabled(not exists)
        self.disk_hint.setText(
            self.tr(
                "El disco ya existe: el tamaño no se cambia aquí."
            )
            if exists
            else self.tr(
                "El disco se creará al arrancar con el tamaño indicado."
            )
        )

    def _pick_iso(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Seleccionar imagen ISO"),
            str(Path.home()),
            self.tr("Imágenes ISO (*.iso);;Todos los ficheros (*)"),
        )
        if path:
            self.iso_edit.setText(path)

    def _pick_floppy(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Seleccionar imagen de disquete"),
            str(Path.home()),
            self.tr("Imágenes de disquete (*.img);;Todos los ficheros (*)"),
        )
        if path:
            self.floppy_edit.setText(path)

    def _pick_disk(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Seleccionar disco virtual"),
            str(Path.home()),
            self.tr("Discos qcow2 (*.qcow2 *.img);;Todos los ficheros (*)"),
        )
        if path:
            self.disk_path_edit.setText(path)

    # -- guardar ----------------------------------------------------------- #
    def _build_config(self) -> models.VMConfig:
        network = str(self.network_combo.currentData())
        return self.existing.copy_with(
            name=self.name_edit.text().strip() or "vm",
            iso_path=self.iso_edit.text().strip() or None,
            floppy_path=self.floppy_edit.text().strip() or None,
            notes=self.notes_edit.toPlainText(),
            ram_mb=self.ram_spin.value(),
            vcpus=self.cpu_spin.value(),
            arch=str(self.arch_combo.currentData()),
            machine=str(self.machine_combo.currentData()),
            boot_order=str(self.boot_combo.currentData()),
            video=str(self.video_combo.currentData()),
            disk_gb=self.disk_spin.value(),
            disk_path=self.disk_path_edit.text().strip()
            or self.existing.disk_path,
            disk_bus=str(self.disk_bus_combo.currentData()),
            cpu=str(self.cpu_combo.currentData()),
            acpi=self.acpi_cb.isChecked(),
            usb_tablet=self.usb_tablet_cb.isChecked(),
            rtc_localtime=self.rtc_cb.isChecked(),
            sound=str(self.sound_combo.currentData()),
            audio_driver=str(self.audio_driver_combo.currentData()),
            network=network,
            bridge_name=self.bridge_combo.currentText().strip(),
            ssh_port=self.ssh_port_spin.value() if network == "user" else 0,
            nic=str(self.nic_combo.currentData()),
        )

    def accept(self) -> None:
        config = self._build_config()
        errors = config.validate(
            ram_max_mb=self.host.effective_ram_max_mb,
            cores_max=self.host.effective_cores_max,
            existing_names=self.store.names(exclude_id=self.existing.id),
            check_paths=True,
        )
        if errors:
            QMessageBox.warning(
                self,
                self.tr("Configuración no válida"),
                "\n• ".join(errors),
            )
            return
        self.store.save(config)
        self.result_config = config
        super().accept()


class _OperationWorker(QThread):
    """Ejecuta una operación de qemu-img fuera del hilo de la interfaz."""

    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self, task: Callable[[], object], parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._task = task

    def run(self) -> None:
        try:
            result = self._task()
        except Exception as exc:  # noqa: BLE001 - evita dejar la GUI bloqueada
            LOG.exception("Fallo en tarea en segundo plano")
            self.failed.emit(str(exc) or type(exc).__name__)
            return
        self.succeeded.emit(result)


def _make_busy_dialog(
    parent: QWidget, label: str, window_title: str | None = None
) -> QProgressDialog:
    progress = QProgressDialog(label, None, 0, 0, parent)
    progress.setWindowTitle(window_title or label)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setCancelButton(None)
    progress.setMinimumDuration(0)
    progress.setValue(0)
    progress.show()
    return progress


class SnapshotsDialog(QDialog):
    """Instantáneas internas del disco y copias completas en archivo aparte."""

    def __init__(
        self,
        parent: QWidget | None = None,
        existing: models.VMConfig | None = None,
    ) -> None:
        super().__init__(parent)
        if existing is None:
            raise ValueError("La ventana de instantáneas necesita una VM.")
        self.vm = existing
        self._snapshots: list[qemu.SnapshotInfo] = []
        self._worker: _OperationWorker | None = None
        self._progress: QProgressDialog | None = None
        self._busy = False
        self._status_text = ""
        self._load_error = ""

        self.setWindowTitle(
            self.tr("Instantáneas — {name}").format(name=self.vm.name)
        )
        self.resize(600, 440)

        note = QLabel(
            self.tr(
                "Las instantáneas internas guardan el estado del disco dentro "
                "del propio qcow2. Apaga la máquina antes de crearlas, "
                "restaurarlas o borrarlas."
            )
        )
        note.setWordWrap(True)
        note.setObjectName("EmptyLabel")

        self.list = QListWidget()
        self.list.itemSelectionChanged.connect(self._update_buttons)

        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(64)
        self.name_edit.setPlaceholderText(
            self.tr("Nombre de la instantánea (p. ej. antes-de-actualizar)")
        )
        self.name_edit.textChanged.connect(self._refresh_hint)
        self.create_button = QPushButton(self.tr("Crear instantánea"))
        self.create_button.clicked.connect(self._create_snapshot)
        name_row = QHBoxLayout()
        name_row.addWidget(self.name_edit, 1)
        name_row.addWidget(self.create_button)

        self.restore_button = QPushButton(self.tr("Restaurar"))
        self.restore_button.clicked.connect(self._restore_snapshot)
        self.delete_button = QPushButton(self.tr("Eliminar"))
        self.delete_button.clicked.connect(self._delete_snapshot)
        snapshot_buttons = QHBoxLayout()
        snapshot_buttons.addWidget(self.restore_button)
        snapshot_buttons.addWidget(self.delete_button)
        snapshot_buttons.addStretch(1)

        backup_box = QGroupBox(self.tr("Copia completa en archivo aparte"))
        backup_layout = QVBoxLayout(backup_box)
        backup_note = QLabel(
            self.tr(
                "Guarda un qcow2 independiente con el estado actual del disco "
                "(las instantáneas internas no se copian), o restaura una "
                "copia sobre el disco actual de la VM."
            )
        )
        backup_note.setWordWrap(True)
        backup_note.setObjectName("EmptyLabel")
        self.backup_button = QPushButton(self.tr("Guardar copia…"))
        self.backup_button.clicked.connect(self._backup_disk)
        self.restore_backup_button = QPushButton(self.tr("Restaurar copia…"))
        self.restore_backup_button.clicked.connect(self._restore_backup)
        backup_buttons = QHBoxLayout()
        backup_buttons.addWidget(self.backup_button)
        backup_buttons.addWidget(self.restore_backup_button)
        backup_buttons.addStretch(1)
        backup_layout.addWidget(backup_note)
        backup_layout.addLayout(backup_buttons)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setObjectName("EmptyLabel")

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.button(QDialogButtonBox.StandardButton.Close).setText(
            self.tr("Cerrar")
        )
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.addWidget(note)
        layout.addWidget(self.list, 1)
        layout.addLayout(name_row)
        layout.addLayout(snapshot_buttons)
        layout.addWidget(backup_box)
        layout.addWidget(self.hint)
        layout.addWidget(self.buttons)

        self.refresh()

    # -- estado ------------------------------------------------------------ #
    def refresh(self) -> None:
        disk = self.vm.resolved_disk_path()
        selected = self._selected_name()
        try:
            self._snapshots = qemu.list_snapshots(disk)
            self._load_error = ""
        except (qemu.DiskError, core.VibecBoxError) as exc:
            self._snapshots = []
            self._load_error = self.tr(
                "No se pudieron leer las instantáneas: {error}"
            ).format(error=exc)
        self.list.blockSignals(True)
        self.list.clear()
        for snap in self._snapshots:
            label = f"{snap.name} — {snap.date}" if snap.date else snap.name
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, snap.name)
            self.list.addItem(item)
            if snap.name == selected:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self._update_buttons()
        self._refresh_hint()

    def _selected_name(self) -> str | None:
        item = self.list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return str(value) if value else None

    def _name_errors(self, *, check_name: bool = True) -> list[str]:
        disk = self.vm.resolved_disk_path()
        errors: list[str] = []
        if not disk.is_file():
            errors.append(
                self.tr(
                    "El disco no existe todavía ({path}); arranca la VM una "
                    "vez para crearlo."
                ).format(path=disk)
            )
        if check_name:
            errors.extend(
                qemu.snapshot_name_errors(
                    self.name_edit.text(),
                    existing=[snap.name for snap in self._snapshots],
                )
            )
        return errors

    def _refresh_hint(self) -> None:
        if self._busy:
            errors: list[str] = []
        else:
            errors = self._name_errors(
                check_name=bool(self.name_edit.text().strip())
            )
        if errors:
            text = "\n".join(errors)
        elif self._load_error:
            text = self._load_error
        elif self._status_text:
            text = self._status_text
        elif self._snapshots:
            text = self.tr(
                "Selecciona una instantánea para restaurarla o eliminarla."
            )
        else:
            text = self.tr("Esta VM no tiene instantáneas internas.")
        self.hint.setText(text)

    def _update_buttons(self) -> None:
        enabled = not self._busy
        has_selection = self._selected_name() is not None
        self.create_button.setEnabled(enabled)
        self.restore_button.setEnabled(enabled and has_selection)
        self.delete_button.setEnabled(enabled and has_selection)
        self.backup_button.setEnabled(enabled)
        self.restore_backup_button.setEnabled(enabled)
        self.name_edit.setEnabled(enabled)
        self.list.setEnabled(enabled)

    # -- operaciones ------------------------------------------------------- #
    def _create_snapshot(self) -> None:
        if self._busy:
            return
        if not self.name_edit.text().strip():
            QMessageBox.warning(
                self,
                self.tr("Instantánea no válida"),
                self.tr("El nombre de la instantánea no puede estar vacío."),
            )
            return
        errors = self._name_errors()
        if errors:
            QMessageBox.warning(
                self, self.tr("Instantánea no válida"), "\n• ".join(errors)
            )
            return
        name = self.name_edit.text().strip()
        disk = self.vm.resolved_disk_path()
        self._start_task(
            self.tr("Creando instantánea…"),
            lambda: qemu.create_snapshot(disk, name),
            self._on_snapshot_created,
        )

    def _on_snapshot_created(self, _result: object) -> None:
        self.name_edit.clear()
        self._status_text = self.tr("Instantánea creada.")
        self.refresh()

    def _restore_snapshot(self) -> None:
        if self._busy:
            return
        name = self._selected_name()
        if not name:
            return
        answer = QMessageBox.question(
            self,
            self.tr("Restaurar instantánea"),
            self.tr(
                "¿Restaurar «{name}»?\n\nSe descartan los cambios "
                "posteriores del disco."
            ).format(name=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        disk = self.vm.resolved_disk_path()
        self._start_task(
            self.tr("Restaurando instantánea…"),
            lambda: qemu.restore_snapshot(disk, name),
            lambda _result: self._after_action(
                self.tr("Instantánea «{name}» restaurada.").format(name=name)
            ),
        )

    def _delete_snapshot(self) -> None:
        if self._busy:
            return
        name = self._selected_name()
        if not name:
            return
        answer = QMessageBox.question(
            self,
            self.tr("Eliminar instantánea"),
            self.tr("¿Eliminar la instantánea «{name}»?").format(name=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        disk = self.vm.resolved_disk_path()
        self._start_task(
            self.tr("Eliminando instantánea…"),
            lambda: qemu.delete_snapshot(disk, name),
            lambda _result: self._after_action(
                self.tr("Instantánea «{name}» eliminada.").format(name=name)
            ),
        )

    def _after_action(self, message: str) -> None:
        self._status_text = message
        self.refresh()

    def _backup_disk(self) -> None:
        if self._busy:
            return
        disk = self.vm.resolved_disk_path()
        if not disk.is_file():
            QMessageBox.warning(
                self,
                self.tr("Sin disco"),
                self.tr("El disco no existe todavía: {path}").format(path=disk),
            )
            return
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = core.data_home() / "snapshots" / self.vm.id
        folder.mkdir(parents=True, exist_ok=True)
        suggestion = folder / f"{self.vm.slug}-{stamp}.qcow2"
        path, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Guardar copia del disco"),
            str(suggestion),
            self.tr("Imágenes qcow2 (*.qcow2);;Todos los ficheros (*)"),
        )
        if not path:
            return
        destination = Path(path)
        if not destination.suffix:
            destination = destination.with_suffix(".qcow2")
        self._start_task(
            self.tr("Guardando copia del disco…"),
            lambda: qemu.convert_qcow2(disk, destination),
            self._on_backup_saved,
        )

    def _on_backup_saved(self, result: object) -> None:
        self._status_text = self.tr("Copia guardada en: {path}").format(
            path=result
        )
        self._refresh_hint()

    def _restore_backup(self) -> None:
        if self._busy:
            return
        disk = self.vm.resolved_disk_path()
        folder = core.data_home() / "snapshots" / self.vm.id
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Seleccionar copia del disco"),
            str(folder if folder.is_dir() else Path.home()),
            self.tr("Imágenes qcow2 (*.qcow2);;Todos los ficheros (*)"),
        )
        if not path:
            return
        answer = QMessageBox.question(
            self,
            self.tr("Restaurar copia"),
            self.tr(
                "¿Restaurar la copia «{name}» sobre el disco actual?\n\n"
                "Se reemplaza todo el contenido del disco y se pierden sus "
                "instantáneas internas."
            ).format(name=Path(path).name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        backup = Path(path)
        self._start_task(
            self.tr("Restaurando copia del disco…"),
            lambda: qemu.convert_qcow2(backup, disk, force=True),
            lambda _result: self._after_action(
                self.tr("Disco restaurado desde: {path}").format(path=backup)
            ),
        )

    # -- tarea en segundo plano -------------------------------------------- #
    def _start_task(
        self,
        title: str,
        task: Callable[[], object],
        on_success: Callable[[object], None],
    ) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._busy = True
        self._success_callback = on_success
        self._update_buttons()
        self._progress = _make_busy_dialog(self, title)

        worker = _OperationWorker(task, self)
        worker.succeeded.connect(self._handle_success)
        worker.failed.connect(self._on_task_failed)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def _handle_success(self, result: object) -> None:
        self._finish_task()
        callback = self._success_callback
        self._success_callback = None
        if callback is not None:
            callback(result)

    def _finish_task(self) -> None:
        self._busy = False
        self._worker = None
        if self._progress is not None:
            self._progress.setValue(0)
            self._progress.close()
            self._progress.deleteLater()
            self._progress = None
        self._update_buttons()

    def _on_task_failed(self, message: str) -> None:
        self._finish_task()
        QMessageBox.critical(
            self, self.tr("No se pudo completar la operación"), message
        )

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        super().reject()


class CloneVMDialog(QDialog):
    """Clona una VM apagada con qemu-img y guarda una configuración nueva."""

    def __init__(
        self,
        store: models.VMStore,
        parent: QWidget | None = None,
        existing: models.VMConfig | None = None,
    ) -> None:
        super().__init__(parent)
        if existing is None:
            raise ValueError("La ventana de clonado necesita una VM.")
        self.store = store
        self.vm = existing
        self.result_vm: models.VMConfig | None = None
        self._worker: _OperationWorker | None = None
        self._progress: QProgressDialog | None = None
        self._auto_destination = True

        self.setWindowTitle(
            self.tr("Clonar — {name}").format(name=self.vm.name)
        )
        self.resize(620, 300)

        source = self.vm.resolved_disk_path()
        source_label = QLabel(str(source))
        source_label.setObjectName("ValueLabel")
        source_label.setWordWrap(True)
        source_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        suffix = " (copia)"
        base = self.vm.name[: models.MAX_NAME_LENGTH - len(suffix)].rstrip()
        default_name = f"{base}{suffix}"
        self.name_edit = QLineEdit(default_name)
        self.name_edit.setMaxLength(models.MAX_NAME_LENGTH)
        self.name_edit.textChanged.connect(self._name_changed)

        self.destination_edit = QLineEdit()
        self.destination_edit.textEdited.connect(self._destination_edited)
        browse = QPushButton(self.tr("Examinar…"))
        browse.clicked.connect(self._pick_destination)
        destination_row = QHBoxLayout()
        destination_row.addWidget(self.destination_edit, 1)
        destination_row.addWidget(browse)
        self._set_suggested_destination()

        note = QLabel(
            self.tr(
                "La copia tendrá su propio disco qcow2 y una configuración "
                "nueva (nombre, identificador y ruta). La VM original no cambia."
            )
        )
        note.setWordWrap(True)
        note.setObjectName("EmptyLabel")

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setObjectName("EmptyLabel")

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            self.tr("Clonar")
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            self.tr("Cancelar")
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        form = QFormLayout()
        form.addRow(self.tr("Disco original:"), source_label)
        form.addRow(self.tr("Nombre de la copia:"), self.name_edit)
        form.addRow(self.tr("Disco de la copia:"), destination_row)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(self.hint)
        layout.addWidget(self.buttons)

        self._refresh_hint()

    # -- campos ------------------------------------------------------------ #
    def _set_suggested_destination(self) -> None:
        name = self.name_edit.text().strip() or "vm"
        suggestion = models.VMConfig(name=name).default_disk_path()
        self.destination_edit.setText(str(suggestion))

    def _name_changed(self, _text: str) -> None:
        if self._auto_destination:
            self._set_suggested_destination()
        self._refresh_hint()

    def _destination_edited(self, _text: str) -> None:
        self._auto_destination = False
        self._refresh_hint()

    def _pick_destination(self) -> None:
        current = self.destination_edit.text().strip() or str(Path.home())
        path, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Seleccionar disco de la copia"),
            current,
            self.tr("Imágenes qcow2 (*.qcow2);;Todos los ficheros (*)"),
        )
        if path:
            target = Path(path)
            self.destination_edit.setText(
                str(target) if target.suffix else f"{target}.qcow2"
            )
            self._auto_destination = False
            self._refresh_hint()

    # -- validación -------------------------------------------------------- #
    def _errors(self) -> list[str]:
        errors = models.name_errors(
            self.name_edit.text(), existing_names=self.store.names()
        )
        source = self.vm.resolved_disk_path()
        if not source.is_file():
            errors.append(
                self.tr(
                    "El disco original no existe todavía: {path}"
                ).format(path=source)
            )
        destination = self.destination_edit.text().strip()
        if not destination:
            errors.append(
                self.tr("Indica el fichero de disco de la copia (.qcow2).")
            )
        else:
            dest = Path(destination).expanduser()
            if dest.is_dir():
                errors.append(
                    self.tr("El destino es un directorio: {path}").format(
                        path=dest
                    )
                )
            elif dest.exists():
                errors.append(
                    self.tr(
                        "El destino ya existe: {path}. Elige otro fichero."
                    ).format(path=dest)
                )
            try:
                if dest.resolve() == source.resolve():
                    errors.append(
                        self.tr(
                            "El destino no puede ser el mismo disco que la VM "
                            "original."
                        )
                    )
            except OSError:
                pass
        return errors

    def _refresh_hint(self) -> None:
        errors = self._errors()
        self.hint.setText(
            "\n".join(errors)
            if errors
            else self.tr(
                "Se copiará el disco completo y se creará una VM apagada con "
                "la misma configuración."
            )
        )

    # -- ejecución --------------------------------------------------------- #
    def _close_progress(self) -> None:
        self.buttons.setEnabled(True)
        self.name_edit.setEnabled(True)
        self.destination_edit.setEnabled(True)
        self._worker = None
        if self._progress is not None:
            self._progress.setValue(0)
            self._progress.close()
            self._progress.deleteLater()
            self._progress = None

    def accept(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        errors = self._errors()
        if errors:
            QMessageBox.warning(
                self, self.tr("Datos no válidos"), "\n• ".join(errors)
            )
            return
        name = self.name_edit.text().strip()
        destination = str(
            Path(self.destination_edit.text().strip()).expanduser()
        )
        self.buttons.setEnabled(False)
        self.name_edit.setEnabled(False)
        self.destination_edit.setEnabled(False)

        self._progress = _make_busy_dialog(
            self,
            self.tr("Clonando el disco de la VM…"),
            self.tr("Clonar máquina virtual"),
        )

        worker = _OperationWorker(
            lambda: qemu.clone_vm(
                self.vm,
                name,
                store=self.store,
                disk_path=destination,
            ),
            self,
        )
        worker.succeeded.connect(self._on_cloned)
        worker.failed.connect(self._on_clone_failed)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def _on_cloned(self, result: object) -> None:
        self._close_progress()
        if isinstance(result, models.VMConfig):
            self.result_vm = result
        super().accept()

    def _on_clone_failed(self, message: str) -> None:
        self._close_progress()
        QMessageBox.critical(
            self, self.tr("No se pudo clonar la máquina"), message
        )

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        super().reject()


# --------------------------------------------------------------------------- #
# Diagnóstico del host
# --------------------------------------------------------------------------- #
class DiagnosticsDialog(QDialog):
    def __init__(
        self,
        host: HostInfo,
        parent: QWidget | None = None,
        *,
        snapshot: dict[str, object] | None = None,
    ) -> None:
        super().__init__(parent)
        self.host = host
        self.setWindowTitle(self.tr("Diagnóstico del host"))
        self.resize(720, 520)

        if snapshot is None:
            snapshot = core.environment_snapshot()
        self.report_text = self._format_report(snapshot, host)

        self.text = QPlainTextEdit(self.report_text)
        self.text.setReadOnly(True)

        self.copy_button = QPushButton(self.tr("Copiar"))
        self.copy_button.clicked.connect(self._copy)
        self.copy_status = QLabel()
        self.copy_status.setObjectName("EmptyLabel")
        self.copy_status.setVisible(False)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.addButton(self.copy_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.addWidget(self.text)
        layout.addWidget(self.copy_status)
        layout.addWidget(buttons)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.report_text)
        self.copy_status.setText(self.tr("Reporte copiado al portapapeles."))
        self.copy_status.setVisible(True)

    def _format_report(
        self, snapshot: dict[str, object], host: HostInfo
    ) -> str:
        lines: list[str] = []
        lines.append(
            self.tr("Aplicación:        {app}").format(
                app=snapshot.get("app", core.APP_NAME)
            )
        )
        lines.append(
            self.tr("Python:            {version}").format(
                version=snapshot.get("python", sys.version.split()[0])
            )
        )
        lines.append(
            self.tr("Plataforma:        {platform}").format(
                platform=snapshot.get("platform", self.tr("desconocida"))
            )
        )
        host_arch = snapshot.get("host_arch")
        if host_arch:
            lines.append(
                self.tr("Arquitectura host: {arch}").format(arch=host_arch)
            )
        lines.append("")

        kvm = snapshot.get("kvm")
        if isinstance(kvm, core.KvmStatus):
            state = self.tr("utilizable") if kvm.usable else self.tr("NO utilizable")
            lines.append(
                self.tr(
                    "KVM:               {device} | grupo={group} | "
                    "char={char} r={readable} w={writable} | {state}"
                ).format(
                    device=kvm.device,
                    group=kvm.group or "?",
                    char=self.tr("sí") if kvm.is_char_device else self.tr("no"),
                    readable=self.tr("sí") if kvm.readable else self.tr("no"),
                    writable=self.tr("sí") if kvm.writable else self.tr("no"),
                    state=state,
                )
            )
        else:
            lines.append(self.tr("KVM:               no comprobado"))

        ram_mb = snapshot.get("ram_max_mb")
        if isinstance(ram_mb, int):
            lines.append(
                self.tr("RAM máxima:        {ram} MB ({gib:.1f} GiB)").format(
                    ram=ram_mb, gib=ram_mb / 1024
                )
            )
        else:
            lines.append(self.tr("RAM máxima:        no disponible"))
        cores = snapshot.get("cores_max")
        lines.append(
            self.tr("CPUs lógicas:      {cores}").format(
                cores=cores
                if isinstance(cores, int)
                else self.tr("no disponible")
            )
        )

        bin_dir = snapshot.get("bin_dir")
        if bin_dir:
            state = (
                self.tr("existe")
                if snapshot.get("bin_dir_exists")
                else self.tr("se creará en la primera descarga")
            )
            lines.append(
                self.tr("Directorio bin.:   {path} ({state})").format(
                    path=bin_dir, state=state
                )
            )

        binaries = snapshot.get("binaries")
        if isinstance(binaries, dict):
            for name in core.MANAGED_BINARIES:
                status = binaries.get(name)
                if isinstance(status, core.BinaryStatus):
                    lines.append(
                        self.tr(
                            "{name}: {source} {path} | {version}"
                        ).format(
                            name=name,
                            source=status.source,
                            path=status.path or self.tr("no encontrado"),
                            version=status.version
                            or self.tr("versión desconocida"),
                        )
                    )
                else:
                    lines.append(
                        self.tr("{name}: no comprobado").format(name=name)
                    )
        else:
            lines.append(self.tr("Binarios:          no comprobados"))

        arch_binaries = snapshot.get("arch_binaries")
        if isinstance(arch_binaries, dict):
            for arch in models.ARCHES:
                status = arch_binaries.get(arch)
                if not isinstance(status, core.BinaryStatus):
                    continue
                lines.append(
                    self.tr("QEMU {arch}: {path} | {version}").format(
                        arch=arch,
                        path=status.path or self.tr("no encontrado"),
                        version=status.version
                        or self.tr("versión desconocida"),
                    )
                )

        display = snapshot.get("qemu_display")
        if display is None:
            lines.append(
                self.tr("Backends de vídeo: no comprobados (falta qemu-system)")
            )
        elif isinstance(display, core.DisplaySupport):
            if not display.probed:
                lines.append(
                    self.tr(
                        "Backends de vídeo: error al consultar ({error})"
                    ).format(error=display.error)
                )
            else:
                lines.append(
                    self.tr("Backends de vídeo: {backends}").format(
                        backends=", ".join(sorted(display.backends))
                    )
                )
                lines.append(
                    self.tr("Ventana nativa:    {state}").format(
                        state=self.tr("sí (GTK/SDL)")
                        if display.has_window_backend
                        else self.tr("NO (headless)")
                    )
                )
        else:
            lines.append(self.tr("Backends de vídeo: no comprobados"))

        if ram_mb is None and host.ram_error:
            lines.append(
                self.tr("Aviso RAM:         {error}").format(
                    error=host.ram_error
                )
            )
        lines.append("")
        lines.append(
            self.tr(
                "Etapa actual: 4 (lanzamiento con QProcess y ciclo de vida real)."
            )
        )
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Importar imagen desde una partición o disco real
# --------------------------------------------------------------------------- #
class _ImportWorker(QThread):
    """Ejecuta la conversión qemu-img fuera del hilo de la interfaz."""

    succeeded = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(
        self, source: str, destination: str, parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._source = source
        self._destination = destination

    def run(self) -> None:
        try:
            output = qemu.import_disk_image(
                self._source, self._destination, force=True
            )
        except (qemu.DiskError, core.VibecBoxError) as exc:
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(str(output))


class ImportDiskDialog(QDialog):
    """Crea una imagen qcow2 a partir de una partición o disco real."""

    def __init__(
        self,
        store: models.VMStore,
        host: HostInfo,
        parent: QWidget | None = None,
        *,
        devices: list[qemu.BlockDevice] | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.host = host
        self._injected_devices = devices
        self._devices: dict[str, qemu.BlockDevice] = {}
        self.result_vm: models.VMConfig | None = None
        self._worker: _ImportWorker | None = None
        self._progress: QProgressDialog | None = None

        self.setWindowTitle(self.tr("Crear imagen desde partición"))
        self.resize(660, 340)

        self.device_combo = QComboBox()
        self.refresh_button = QPushButton(self.tr("Actualizar"))
        self.refresh_button.clicked.connect(self.refresh_devices)
        self.device_combo.currentIndexChanged.connect(self._refresh_hint)
        device_row = QHBoxLayout()
        device_row.addWidget(self.device_combo, 1)
        device_row.addWidget(self.refresh_button)

        self.device_info = QLabel("—")
        self.device_info.setObjectName("EmptyLabel")
        self.device_info.setWordWrap(True)

        self.destination_edit = QLineEdit()
        self.destination_edit.setPlaceholderText(
            self.tr("/ruta/al/disco.qcow2")
        )
        self.destination_edit.textChanged.connect(self._refresh_hint)
        browse = QPushButton(self.tr("Examinar…"))
        browse.clicked.connect(self._pick_destination)
        destination_row = QHBoxLayout()
        destination_row.addWidget(self.destination_edit, 1)
        destination_row.addWidget(browse)

        self.vm_checkbox = QCheckBox(
            self.tr("Crear una máquina virtual con esta imagen")
        )
        self.vm_checkbox.setChecked(True)
        self.vm_checkbox.toggled.connect(self._on_vm_toggled)

        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(models.MAX_NAME_LENGTH)
        self.name_edit.textChanged.connect(self._refresh_hint)

        self.hint = QLabel()
        self.hint.setObjectName("EmptyLabel")
        self.hint.setWordWrap(True)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            self.tr("Crear imagen")
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        form = QFormLayout()
        form.addRow(self.tr("Origen:"), device_row)
        form.addRow(self.device_info)
        form.addRow(self.tr("Destino (qcow2):"), destination_row)
        form.addRow(self.vm_checkbox)
        form.addRow(self.tr("Nombre de la VM:"), self.name_edit)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.hint)
        layout.addWidget(self.buttons)

        self.refresh_devices()
        self._on_vm_toggled(self.vm_checkbox.isChecked())

    # -- dispositivos ------------------------------------------------------- #
    def refresh_devices(self) -> None:
        """Rellena el selector con los discos y particiones del host."""
        devices = (
            list(self._injected_devices)
            if self._injected_devices is not None
            else qemu.list_block_devices()
        )
        self._devices = {device.path: device for device in devices}
        previous = self.device_combo.currentData()
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        for device in devices:
            kind = (
                self.tr("partición")
                if device.is_partition
                else self.tr("disco completo")
            )
            permission = (
                self.tr("legible")
                if device.readable
                else self.tr("sin permiso de lectura")
            )
            self.device_combo.addItem(
                self.tr("{path} — {size} ({kind}, {perm}) ").format(
                    path=device.path,
                    size=_format_size(device.size_bytes),
                    kind=kind,
                    perm=permission,
                ).strip(),
                device.path,
            )
        if previous:
            index = self.device_combo.findData(previous)
            if index >= 0:
                self.device_combo.setCurrentIndex(index)
        self.device_combo.blockSignals(False)

        selected = self._selected_device()
        if not self.destination_edit.text().strip() and selected is not None:
            self.destination_edit.setText(str(self._suggest_destination(selected)))
        if not self.name_edit.text().strip() and selected is not None:
            self.name_edit.setText(selected.name)
        self._refresh_hint()

    def _selected_device(self) -> qemu.BlockDevice | None:
        current = self.device_combo.currentData()
        return self._devices.get(str(current)) if current else None

    def _suggest_destination(self, device: qemu.BlockDevice) -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        return core.data_home() / "disks" / f"{device.name}-{stamp}.qcow2"

    def _pick_destination(self) -> None:
        current = self.destination_edit.text().strip()
        path, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Seleccionar imagen de destino"),
            current or str(Path.home()),
            self.tr("Imágenes qcow2 (*.qcow2);;Todos los ficheros (*)"),
        )
        if path:
            target = Path(path)
            self.destination_edit.setText(
                str(target) if target.suffix else f"{target}.qcow2"
            )

    def _on_vm_toggled(self, checked: bool) -> None:
        self.name_edit.setEnabled(checked)
        self._refresh_hint()

    # -- validación -------------------------------------------------------- #
    def _errors(self) -> list[str]:
        errors: list[str] = []
        device = self._selected_device()
        if device is None:
            errors.append(self.tr("Selecciona una partición o un disco."))
        elif not device.readable:
            errors.append(
                self.tr(
                    "Sin permiso de lectura sobre {path}. Añade tu usuario al "
                    "grupo «disk» o concede una ACL de lectura con: sudo "
                    "setfacl -m u:$USER:r {path}. vibecBox no usa sudo."
                ).format(path=device.path)
            )
        destination = self.destination_edit.text().strip()
        if not destination:
            errors.append(self.tr("Indica el fichero de destino (.qcow2)."))
        else:
            dest = Path(destination).expanduser()
            if dest.is_dir():
                errors.append(
                    self.tr("El destino es un directorio: {path}").format(path=dest)
                )
            elif device is not None and dest == Path(device.path):
                errors.append(
                    self.tr("El destino no puede ser el mismo dispositivo de origen.")
                )
        if self.vm_checkbox.isChecked():
            errors.extend(
                models.name_errors(
                    self.name_edit.text(), existing_names=self.store.names()
                )
            )
        return errors

    def _refresh_hint(self) -> None:
        device = self._selected_device()
        if device is None:
            self.device_info.setText("—")
        else:
            parts = [device.model or device.path]
            if device.is_partition:
                parts.append(
                    self.tr(
                        "Partición: la imagen contendrá solo esta partición y "
                        "no la tabla de particiones del disco."
                    )
                )
            if not device.readable:
                parts.append(
                    self.tr(
                        "Para dar lectura solo a tu usuario: "
                        "sudo setfacl -m u:$USER:r {path}"
                    ).format(path=device.path)
                )
            self.device_info.setText("\n".join(parts))
        errors = self._errors()
        self.hint.setText(
            "\n".join(errors)
            if errors
            else self.tr(
                "El contenido se copia tal cual (raw → qcow2). La conversión "
                "puede tardar según el tamaño del dispositivo."
            )
        )

    # -- ejecución --------------------------------------------------------- #
    def accept(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        errors = self._errors()
        if errors:
            QMessageBox.warning(
                self, self.tr("Datos no válidos"), "\n• ".join(errors)
            )
            return
        device = self._selected_device()
        assert device is not None
        destination = str(Path(self.destination_edit.text().strip()).expanduser())

        self.buttons.setEnabled(False)
        self._progress = QProgressDialog(
            self.tr("Convirtiendo {src} en imagen qcow2…").format(src=device.path),
            None,
            0,
            0,
            self,
        )
        self._progress.setWindowTitle(self.tr("Crear imagen desde partición"))
        self._progress.setWindowModality(Qt.WindowModality.WindowModal)
        self._progress.setCancelButton(None)
        self._progress.setMinimumDuration(0)
        self._progress.setValue(0)
        self._progress.show()

        self._worker = _ImportWorker(device.path, destination, self)
        self._worker.succeeded.connect(self._on_import_succeeded)
        self._worker.failed.connect(self._on_import_failed)
        self._worker.start()

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        super().reject()

    def _close_progress(self) -> None:
        if self._progress is not None:
            self._progress.setValue(0)
            self._progress.close()
            self._progress.deleteLater()
            self._progress = None
        self.buttons.setEnabled(True)

    def _on_import_succeeded(self, output: str) -> None:
        self._close_progress()
        if self.vm_checkbox.isChecked():
            try:
                vm = self._build_vm(Path(output))
            except (OSError, ValueError, core.VibecBoxError) as exc:
                QMessageBox.warning(
                    self, self.tr("No se pudo crear la VM"), str(exc)
                )
                return
            self.result_vm = vm
        QMessageBox.information(
            self,
            self.tr("Imagen creada"),
            self.tr("La imagen se creó en:\n{path}").format(path=output),
        )
        super().accept()

    def _on_import_failed(self, message: str) -> None:
        self._close_progress()
        QMessageBox.critical(
            self, self.tr("No se pudo crear la imagen"), message
        )

    def _build_vm(self, image: Path) -> models.VMConfig:
        disk_gb = 20
        try:
            info = qemu.disk_info(image)
            virtual = info.get("virtual-size")
            if isinstance(virtual, int) and virtual > 0:
                disk_gb = max(
                    models.MIN_DISK_GB,
                    min(
                        models.MAX_DISK_GB,
                        -(-virtual // 1024**3),
                    ),
                )
        except (qemu.DiskError, core.VibecBoxError):
            pass
        vm = models.VMConfig(
            name=self.name_edit.text().strip(),
            disk_gb=disk_gb,
            disk_path=str(image),
        )
        errors = vm.validate(
            ram_max_mb=self.host.effective_ram_max_mb,
            cores_max=self.host.effective_cores_max,
            existing_names=self.store.names(),
        )
        if errors:
            raise ValueError("; ".join(errors))
        self.store.save(vm)
        return vm


# --------------------------------------------------------------------------- #
# Ventana principal
# --------------------------------------------------------------------------- #
class MainWindow(QMainWindow):
    def __init__(self, host: HostInfo, store: models.VMStore | None = None) -> None:
        super().__init__()
        self.host = host
        self.store = store or models.VMStore()
        self._settings = QSettings("vibecBox", "vibecBox")
        self.runners: dict[str, runner.VMRunner] = {}

        self.setWindowTitle(
            self.tr("vibecBox — vibecBox is not VirtualBox")
        )
        self.resize(1080, 680)
        self.setMinimumSize(880, 520)

        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_central()
        self._build_log_dock()
        self._build_statusbar()

        geometry = self._settings.value("window/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

        self._reconcile_states()
        self.refresh()

    # -- construcción ------------------------------------------------------ #
    def _build_actions(self) -> None:
        self.act_new = QAction(
            standard_icon(self, QStyle.StandardPixmap.SP_FileDialogNewFolder),
            self.tr("&Nueva"),
            self,
        )
        self.act_new.setShortcut("Ctrl+N")
        self.act_new.setStatusTip(self.tr("Crear una máquina virtual"))
        self.act_new.triggered.connect(self.new_vm)

        self.act_edit = QAction(
            standard_icon(self, QStyle.StandardPixmap.SP_FileDialogDetailedView),
            self.tr("&Configuración"),
            self,
        )
        self.act_edit.setShortcut("Ctrl+E")
        self.act_edit.setStatusTip(self.tr("Editar la máquina seleccionada"))
        self.act_edit.triggered.connect(self.edit_vm)

        self.act_snapshots = QAction(self.tr("&Instantáneas…"), self)
        self.act_snapshots.setStatusTip(
            self.tr("Crear, restaurar o borrar instantáneas del disco")
        )
        self.act_snapshots.triggered.connect(self.snapshots_vm)

        self.act_clone = QAction(self.tr("C&lonar…"), self)
        self.act_clone.setStatusTip(
            self.tr("Crear una copia completa de la máquina seleccionada")
        )
        self.act_clone.triggered.connect(self.clone_vm)

        self.act_start = QAction(
            standard_icon(self, QStyle.StandardPixmap.SP_MediaPlay),
            self.tr("&Iniciar"),
            self,
        )
        self.act_start.setShortcut("Ctrl+Return")
        self.act_start.setStatusTip(self.tr("Iniciar la máquina seleccionada"))
        self.act_start.triggered.connect(self.start_vm)

        self.act_stop = QAction(
            standard_icon(self, QStyle.StandardPixmap.SP_MediaStop),
            self.tr("Apa&gar"),
            self,
        )
        self.act_stop.setShortcut("Ctrl+.")
        self.act_stop.setStatusTip(
            self.tr("Pedir un apagado ordenado al invitado")
        )
        self.act_stop.triggered.connect(self.stop_vm)

        self.act_force = QAction(self.tr("Forzar parada"), self)
        self.act_force.setShortcut("Ctrl+Shift+.")
        self.act_force.setStatusTip(
            self.tr("Terminar QEMU inmediatamente (SIGKILL)")
        )
        self.act_force.triggered.connect(self.force_stop_vm)

        self.act_delete = QAction(
            standard_icon(self, QStyle.StandardPixmap.SP_TrashIcon),
            self.tr("E&liminar"),
            self,
        )
        self.act_delete.setShortcut("Ctrl+Delete")
        self.act_delete.setStatusTip(
            self.tr("Eliminar la máquina seleccionada")
        )
        self.act_delete.triggered.connect(self.delete_vm)

        self.act_import = QAction(
            self.tr("Crear imagen desde &partición…"), self
        )
        self.act_import.setStatusTip(
            self.tr(
                "Crear un disco qcow2 a partir de una partición o un disco real"
            )
        )
        self.act_import.triggered.connect(self.import_disk)

        self.act_refresh = QAction(
            standard_icon(self, QStyle.StandardPixmap.SP_BrowserReload),
            self.tr("A&ctualizar"),
            self,
        )
        self.act_refresh.setShortcut("F5")
        self.act_refresh.triggered.connect(self.refresh)

        self.act_diagnostics = QAction(
            self.tr("&Diagnóstico del host"), self
        )
        self.act_diagnostics.triggered.connect(self.show_diagnostics)

        self.act_quit = QAction(self.tr("&Salir"), self)
        self.act_quit.setShortcut("Ctrl+Q")
        self.act_quit.triggered.connect(self.close)

        self.act_about = QAction(self.tr("&Acerca de vibecBox"), self)
        self.act_about.triggered.connect(self.show_about)

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu(self.tr("&Archivo"))
        file_menu.addAction(self.act_new)
        file_menu.addAction(self.act_import)
        file_menu.addSeparator()
        file_menu.addAction(self.act_quit)

        machine_menu = bar.addMenu(self.tr("&Máquina"))
        machine_menu.addAction(self.act_edit)
        machine_menu.addSeparator()
        machine_menu.addAction(self.act_snapshots)
        machine_menu.addAction(self.act_clone)
        machine_menu.addSeparator()
        machine_menu.addAction(self.act_start)
        machine_menu.addSeparator()
        machine_menu.addAction(self.act_stop)
        machine_menu.addAction(self.act_force)
        machine_menu.addSeparator()
        machine_menu.addAction(self.act_delete)

        view_menu = bar.addMenu(self.tr("&Ver"))
        view_menu.addAction(self.act_refresh)
        self.view_menu = view_menu

        help_menu = bar.addMenu(self.tr("A&yuda"))
        help_menu.addAction(self.act_diagnostics)
        help_menu.addSeparator()
        help_menu.addAction(self.act_about)

    def _build_toolbar(self) -> None:
        toolbar = QToolBar(self.tr("Principal"), self)
        toolbar.setMovable(False)
        toolbar.setIconSize(QSize(18, 18))
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toolbar.addAction(self.act_new)
        toolbar.addAction(self.act_edit)
        toolbar.addSeparator()
        toolbar.addAction(self.act_start)
        toolbar.addAction(self.act_stop)
        toolbar.addAction(self.act_force)
        toolbar.addSeparator()
        toolbar.addAction(self.act_delete)
        self.addToolBar(toolbar)

    def _build_central(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QGroupBox(self.tr("Máquinas virtuales"))
        left_layout = QVBoxLayout(left)

        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setIconSize(QSize(12, 12))
        self.list.itemSelectionChanged.connect(self._update_actions)
        self.list.itemDoubleClicked.connect(lambda _item: self.edit_vm())

        self.empty = QLabel(
            self.tr(
                "No hay máquinas virtuales.\n\nPulsa «Nueva» para crear la primera."
            )
        )
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setObjectName("EmptyLabel")
        self.empty.setWordWrap(True)

        self.stack = QWidget()
        stack_layout = QStackedLayout(self.stack)
        stack_layout.setContentsMargins(0, 0, 0, 0)
        stack_layout.addWidget(self.list)
        stack_layout.addWidget(self.empty)
        self._stack_layout = stack_layout

        left_layout.addWidget(self.stack)
        splitter.addWidget(left)

        right = QGroupBox(self.tr("Detalles"))
        right_layout = QVBoxLayout(right)

        details_scroll = QScrollArea()
        details_scroll.setWidgetResizable(True)
        details_scroll.setFrameShape(QFrame.Shape.NoFrame)
        details_host = QWidget()
        self.details_form = QFormLayout(details_host)
        self.details_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.details_form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )

        self.detail_labels: dict[str, QLabel] = {}
        for key, title in (
            ("name", "Nombre"),
            ("state", "Estado"),
            ("arch", "Arquitectura"),
            ("ram", "Memoria"),
            ("vcpus", "Procesadores"),
            ("disk", "Disco"),
            ("disk_path", "Fichero de disco"),
            ("iso", "ISO de instalación"),
            ("floppy", "Disquete"),
            ("network", "Red"),
            ("nic", "Tarjeta de red"),
            ("sound", "Sonido"),
            ("machine", "Tipo de máquina"),
            ("cpu", "CPU"),
            ("template", "Plantilla"),
            ("video", "Vídeo"),
            ("boot", "Arranque"),
            ("created", "Creada"),
            ("id", "Identificador"),
        ):
            value = QLabel("—")
            value.setObjectName("ValueLabel")
            value.setWordWrap(True)
            value.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            self.detail_labels[key] = value
            self.details_form.addRow(self.tr(title) + ":", value)

        details_scroll.setWidget(details_host)
        right_layout.addWidget(details_scroll, 1)

        buttons = QHBoxLayout()
        self.btn_start = QPushButton(self.tr("Iniciar"))
        self.btn_start.setIcon(standard_icon(self, QStyle.StandardPixmap.SP_MediaPlay))
        self.btn_start.clicked.connect(self.start_vm)
        self.btn_stop = QPushButton(self.tr("Apagar"))
        self.btn_stop.setIcon(standard_icon(self, QStyle.StandardPixmap.SP_MediaStop))
        self.btn_stop.clicked.connect(self.stop_vm)
        self.btn_force = QPushButton(self.tr("Forzar"))
        self.btn_force.clicked.connect(self.force_stop_vm)
        self.btn_edit = QPushButton(self.tr("Configuración"))
        self.btn_edit.setIcon(standard_icon(self, QStyle.StandardPixmap.SP_FileDialogDetailedView))
        self.btn_edit.clicked.connect(self.edit_vm)
        self.btn_delete = QPushButton(self.tr("Eliminar"))
        self.btn_delete.setIcon(standard_icon(self, QStyle.StandardPixmap.SP_TrashIcon))
        self.btn_delete.clicked.connect(self.delete_vm)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_start)
        buttons.addWidget(self.btn_stop)
        buttons.addWidget(self.btn_force)
        buttons.addWidget(self.btn_edit)
        buttons.addWidget(self.btn_delete)
        right_layout.addLayout(buttons)

        splitter.addWidget(right)
        splitter.setSizes([320, 760])
        self.setCentralWidget(splitter)

    def _build_log_dock(self) -> None:
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log_view.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        self.log_view.setObjectName("LogView")
        self.log_view.setPlaceholderText(
            self.tr(
                "Aquí aparecerá la salida de QEMU al iniciar una máquina virtual."
            )
        )

        clear = QPushButton(self.tr("Limpiar"))
        clear.clicked.connect(self.log_view.clear)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.log_view, 1)
        layout.addWidget(clear)

        dock = QDockWidget(self.tr("Salida de QEMU"), self)
        dock.setObjectName("LogDock")
        dock.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
        )
        dock.setWidget(container)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
        self.log_dock = dock
        if getattr(self, "view_menu", None) is not None:
            self.view_menu.addSeparator()
            self.view_menu.addAction(dock.toggleViewAction())

    def _build_statusbar(self) -> None:
        bar = self.statusBar()
        kvm = self.tr("sí") if self.host.kvm_ok else self.tr("NO")
        bar.addWidget(QLabel(self.tr("KVM: {state}").format(state=kvm)))
        bar.addWidget(
            QLabel(
                self.tr("RAM: {ram} MB").format(
                    ram=self.host.effective_ram_max_mb
                )
            )
        )
        bar.addWidget(
            QLabel(
                self.tr("CPUs: {cores}").format(
                    cores=self.host.effective_cores_max
                )
            )
        )
        for arch in models.ARCHES:
            if arch == models.DEFAULT_ARCH:
                continue
            available = self.host.qemu_for(arch) is not None
            arch_label = QLabel(
                self.tr("{arch}: {state}").format(
                    arch=arch,
                    state=self.tr("sí") if available else self.tr("no"),
                )
            )
            arch_label.setToolTip(
                self.tr("QEMU para {binary}").format(
                    binary=core.qemu_binary_for(arch)
                )
            )
            if not available:
                arch_label.setStyleSheet("color: #7b8798;")
            bar.addPermanentWidget(arch_label)

        version = (
            self.host.qemu_version or self.tr("QEMU no encontrado")
        ).replace("QEMU emulator version ", "")
        source = (
            self.tr("PATH")
            if self.host.qemu_path and self.host.qemu_path.startswith("/usr")
            else self.tr("managed")
        )
        qemu_label = QLabel(
            self.tr("QEMU {version} ({source})").format(
                version=version, source=source
            )
        )
        bar.addPermanentWidget(qemu_label)

        if self.host.display is not None and not self.host.display.has_window_backend:
            warning = QLabel(
                self.tr("⚠ Sin GTK/SDL: no se podrá abrir ventana")
            )
            warning.setStyleSheet("color: #c0392b; font-weight: 600;")
            warning.setToolTip(
                self.tr(
                    "El QEMU resuelto es headless. Instala QEMU de la distro "
                    "para poder abrir la ventana de la VM en la Etapa 4."
                )
            )
            bar.addPermanentWidget(warning)

    # -- estado ------------------------------------------------------------ #
    def refresh(self) -> None:
        selected = self.selected_vm()
        selected_id = selected.id if selected else None

        vms = self.store.list()
        self.list.clear()
        for vm in vms:
            item = QListWidgetItem(
                state_icon(vm.state),
                self.tr("{name}   ·   {state}").format(
                    name=vm.name, state=self.tr(vm.state.label)
                ),
            )
            item.setData(Qt.ItemDataRole.UserRole, vm.id)
            item.setToolTip(
                self.tr("{ram} MB · {vcpus} vCPU · {disk} GB").format(
                    ram=vm.ram_mb, vcpus=vm.vcpus, disk=vm.disk_gb
                )
            )
            self.list.addItem(item)

        self._stack_layout.setCurrentWidget(self.list if vms else self.empty)

        if selected_id:
            self._select_id(selected_id)
        elif vms:
            self.list.setCurrentRow(0)

        self._update_actions()
        self.statusBar().showMessage(
            self.tr("{count} máquina(s) virtual(es)").format(count=len(vms)),
            4000,
        )

    def selected_vm(self) -> models.VMConfig | None:
        item = self.list.currentItem()
        if item is None:
            return None
        vm_id = item.data(Qt.ItemDataRole.UserRole)
        return self.store.get(str(vm_id)) if vm_id else None

    def _select_id(self, vm_id: str) -> None:
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == vm_id:
                self.list.setCurrentRow(row)
                return

    def _reconcile_states(self) -> None:
        """Al arrancar no hay procesos hijos: ningún estado «vivo» es real."""
        for vm in self.store.list():
            if vm.state != models.VMState.STOPPED:
                LOG.info("Reconciliando %s: %s → stopped", vm.name, vm.state.value)
                try:
                    self.store.save(vm.copy_with(state=models.VMState.STOPPED))
                except (OSError, ValueError) as exc:
                    LOG.warning("No se pudo reconciliar %s: %s", vm.name, exc)

    def _is_running(self, vm_id: str) -> bool:
        active = self.runners.get(vm_id)
        return active is not None and active.is_running

    def _update_actions(self) -> None:
        vm = self.selected_vm()
        present = vm is not None
        running = present and self._is_running(vm.id)

        self.act_start.setEnabled(present and not running)
        self.act_stop.setEnabled(running)
        self.act_force.setEnabled(running)
        self.act_edit.setEnabled(present and not running)
        self.act_snapshots.setEnabled(present and not running)
        self.act_clone.setEnabled(present and not running)
        self.act_delete.setEnabled(present and not running)

        self.btn_start.setEnabled(present and not running)
        self.btn_stop.setEnabled(running)
        self.btn_force.setEnabled(running)
        self.btn_edit.setEnabled(present and not running)
        self.btn_delete.setEnabled(present and not running)

        self._show_details(vm)

    def _show_details(self, vm: models.VMConfig | None) -> None:
        if vm is None:
            for label in self.detail_labels.values():
                label.setText("—")
            return

        network = {
            "user": self.tr("NAT (modo usuario)"),
            "bridge": self.tr("Puente (bridge)"),
            "none": self.tr("Sin red"),
        }.get(vm.network, vm.network)
        if vm.network == "user" and vm.ssh_port:
            network += self.tr(" · SSH 127.0.0.1:{port}→22").format(
                port=vm.ssh_port
            )
        elif vm.network == "bridge":
            network += f" ({vm.bridge_name or qemu.NETWORK_BRIDGE})"
        sound = {
            "none": "—",
            "ac97": "AC97",
            "hda": "Intel HD Audio",
            "es1370": "ES1370",
            "sb16": "Sound Blaster 16",
        }.get(vm.sound, vm.sound)
        template = templates_mod.get_template(vm.template)
        cpu_label = (
            self.tr("Automática")
            if vm.cpu == "auto"
            else self.tr("{cpu} (TCG)").format(cpu=vm.cpu)
        )
        boot = {
            "disk": self.tr("Disco duro"),
            "cdrom": self.tr("CD/ISO"),
            "network": self.tr("Red (PXE)"),
            "floppy": self.tr("Disquete"),
        }.get(vm.boot_order, vm.boot_order)

        values = {
            "name": vm.name,
            "state": self.tr(vm.state.label),
            "arch": (
                vm.arch
                if vm.arch == core.host_arch()
                else self.tr("{arch} (emulada)").format(arch=vm.arch)
            ),
            "ram": self.tr("{ram} MB").format(ram=vm.ram_mb),
            "vcpus": self.tr("{vcpus} vCPU").format(vcpus=vm.vcpus),
            "disk": self.tr("{disk} GB (qcow2)").format(disk=vm.disk_gb),
            "disk_path": str(vm.resolved_disk_path()),
            "iso": vm.iso_path or "—",
            "floppy": vm.floppy_path or "—",
            "network": network,
            "nic": vm.nic,
            "sound": sound,
            "machine": vm.resolved_machine(),
            "cpu": cpu_label,
            "template": template.name if template else "—",
            "video": vm.video,
            "boot": boot,
            "created": vm.created_at,
            "id": vm.id,
        }
        for key, value in values.items():
            self.detail_labels[key].setText(value)

    # -- acciones ---------------------------------------------------------- #
    def new_vm(self) -> None:
        wizard = VMWizard(self.store, self.host, self)
        if wizard.exec() == QWizard.DialogCode.Accepted and wizard.result_config:
            self.refresh()
            self._select_id(wizard.result_config.id)

    def edit_vm(self) -> None:
        vm = self.selected_vm()
        if vm is None:
            return
        if self._is_running(vm.id):
            self.statusBar().showMessage(
                self.tr("Apaga la máquina antes de cambiar su configuración."),
                5000,
            )
            return
        dialog = VMSettingsDialog(self.store, self.host, self, existing=vm)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_config:
            self.refresh()
            self._select_id(dialog.result_config.id)

    def snapshots_vm(self) -> None:
        vm = self.selected_vm()
        if vm is None:
            return
        if self._is_running(vm.id):
            self.statusBar().showMessage(
                self.tr("Apaga la máquina antes de usar las instantáneas."),
                5000,
            )
            return
        SnapshotsDialog(self, existing=vm).exec()

    def clone_vm(self) -> None:
        vm = self.selected_vm()
        if vm is None:
            return
        if self._is_running(vm.id):
            self.statusBar().showMessage(
                self.tr("Apaga la máquina antes de clonarla."), 5000
            )
            return
        dialog = CloneVMDialog(self.store, self, existing=vm)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_vm:
            self.refresh()
            self._select_id(dialog.result_vm.id)
            self.statusBar().showMessage(
                self.tr("Máquina clonada: {name}").format(
                    name=dialog.result_vm.name
                ),
                6000,
            )

    def import_disk(self) -> None:
        dialog = ImportDiskDialog(self.store, self.host, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_vm:
            self.refresh()
            self._select_id(dialog.result_vm.id)
            self.statusBar().showMessage(
                self.tr("Imagen creada: {path}").format(
                    path=dialog.result_vm.disk_path
                ),
                6000,
            )

    def delete_vm(self) -> None:
        vm = self.selected_vm()
        if vm is None:
            return
        if self._is_running(vm.id):
            self.statusBar().showMessage(
                self.tr("Apaga la máquina antes de eliminarla."), 5000
            )
            return
        disk = vm.resolved_disk_path()
        if qemu.disk_is_shared(vm, self.store):
            disk_note = self.tr(
                "El disco {path} también lo usa otra VM: se conserva."
            ).format(path=disk)
        else:
            disk_note = self.tr("Se borrará el disco: {path}").format(path=disk)
        answer = QMessageBox.question(
            self,
            self.tr("Eliminar máquina virtual"),
            self.tr(
                "¿Eliminar «{name}»?\n\n"
                "Se borrarán su configuración y las copias externas guardadas "
                "por vibecBox para esta VM.\n\n{disk_note}"
            ).format(name=vm.name, disk_note=disk_note),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            removed = qemu.delete_vm_files(vm, store=self.store)
        except (qemu.DiskError, OSError) as exc:
            QMessageBox.critical(
                self,
                self.tr("No se pudo eliminar la máquina"),
                self.tr(
                    "No se borraron los archivos de «{name}»:\n\n{error}"
                ).format(name=vm.name, error=exc),
            )
            return
        self.store.delete(vm.id)
        self.refresh()
        self.statusBar().showMessage(
            self.tr("«{name}» eliminada · {count} archivo(s) borrado(s)").format(
                name=vm.name, count=len(removed)
            ),
            6000,
        )

    def start_vm(self) -> None:
        vm = self.selected_vm()
        if vm is None:
            return

        if self._is_running(vm.id):
            return

        display_support = self.host.display_for(vm.arch)
        if display_support is None or not display_support.probed:
            QMessageBox.warning(
                self,
                self.tr("No se pudo comprobar el vídeo"),
                self.tr(
                    "No se pudo consultar `-display help` en el QEMU resuelto "
                    "para {arch} ({binary}).\n"
                    "Instala QEMU para esa arquitectura y vuelve a intentarlo."
                ).format(
                    arch=vm.arch, binary=core.qemu_binary_for(vm.arch)
                ),
            )
            return

        if not display_support.has_window_backend:
            QMessageBox.warning(
                self,
                self.tr("QEMU sin ventana nativa"),
                self.tr(
                    "El QEMU resuelto no incluye GTK ni SDL, así que no puede "
                    "abrir su propia ventana.\n\n"
                    "Instala QEMU de la distro (con GTK/SDL) o define un binario "
                    "con backend de ventana."
                ),
            )
            return

        backends = display_support.backends
        display = "gtk,window-close=on" if "gtk" in backends else "sdl"

        # El plan de arranque se valida antes de crear el disco: si la
        # configuración o el binario fallan, no se deja un disco huérfano y el
        # error se muestra en vez de escapar del slot.
        try:
            active = runner.VMRunner(
                vm,
                self.host,
                display=display,
                qemu_path=self.host.qemu_for(vm.arch),
                parent=self,
            )
        except core.VibecBoxError as exc:
            QMessageBox.critical(
                self,
                self.tr("No se pudo iniciar la máquina"),
                self.tr(
                    "La máquina «{name}» no puede arrancar:\n\n{error}"
                ).format(name=vm.name, error=exc),
            )
            return

        try:
            disk = qemu.create_disk(vm)
        except (qemu.DiskError, core.VibecBoxError) as exc:
            active.deleteLater()
            QMessageBox.critical(
                self,
                self.tr("No se pudo preparar el disco"),
                self.tr(
                    "La máquina «{name}» no puede arrancar:\n\n{error}"
                ).format(name=vm.name, error=exc),
            )
            return

        active.started.connect(self._on_vm_started)
        active.state_changed.connect(self._on_vm_state)
        active.log_line.connect(self._on_log)
        active.finished.connect(self._on_vm_finished)
        self.runners[vm.id] = active

        self.statusBar().showMessage(
            self.tr("Iniciando «{name}» con {display}…").format(
                name=vm.name, display=display.split(",")[0].upper()
            ),
            5000,
        )
        self.log_view.appendPlainText(
            runner.format_log_line(
                vm.name,
                self.tr("Disco listo: {path}").format(path=disk),
            )
        )
        active.start()
        self._update_actions()

    def stop_vm(self) -> None:
        vm = self.selected_vm()
        if vm is None:
            return
        active = self.runners.get(vm.id)
        if active is None or not active.is_running:
            return
        active.stop(graceful=True)
        self.statusBar().showMessage(
            self.tr("Apagado ordenado solicitado a «{name}»…").format(
                name=vm.name
            ),
            5000,
        )
        self._update_actions()

    def force_stop_vm(self) -> None:
        vm = self.selected_vm()
        if vm is None:
            return
        active = self.runners.get(vm.id)
        if active is None or not active.is_running:
            return
        answer = QMessageBox.question(
            self,
            self.tr("Forzar parada"),
            self.tr(
                "¿Terminar «{name}» inmediatamente?\n\n"
                "Se enviará SIGKILL a QEMU: el invitado no podrá cerrar sus "
                "ficheros de forma ordenada y el disco puede quedar "
                "inconsistente."
            ).format(name=vm.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        active.force_kill()
        self.statusBar().showMessage(
            self.tr("Forzando parada de «{name}»…").format(name=vm.name),
            5000,
        )
        self._update_actions()

    # -- señales del runner ------------------------------------------------ #
    def _on_vm_started(self, vm_id: str) -> None:
        vm = self.store.get(vm_id)
        if vm is not None:
            self.statusBar().showMessage(
                self.tr("«{name}» en ejecución.").format(name=vm.name), 5000
            )
        self.refresh()

    def _on_vm_state(self, vm_id: str, state: models.VMState) -> None:
        vm = self.store.get(vm_id)
        if vm is None:
            return
        if vm.state != state:
            try:
                self.store.save(vm.copy_with(state=state))
            except (OSError, ValueError) as exc:
                LOG.warning("No se pudo guardar el estado de %s: %s", vm.name, exc)
        self.refresh()

    def _on_log(self, vm_id: str, line: str) -> None:
        vm = self.store.get(vm_id)
        name = vm.name if vm is not None else vm_id
        self.log_view.appendPlainText(runner.format_log_line(name, line))

    def _on_vm_finished(
        self, vm_id: str, exit_code: int, state: models.VMState
    ) -> None:
        active = self.runners.pop(vm_id, None)
        if active is not None:
            active.deleteLater()
        vm = self.store.get(vm_id)
        if vm is not None:
            self.statusBar().showMessage(
                self.tr("«{name}» terminó con estado {state}.").format(
                    name=vm.name, state=self.tr(state.label)
                ),
                6000,
            )
        self.refresh()

    def show_diagnostics(self) -> None:
        DiagnosticsDialog(self.host, self).exec()

    def show_about(self) -> None:
        QMessageBox.about(
            self,
            self.tr("Acerca de vibecBox"),
            self.tr(
                "<h3>vibecBox</h3>"
                "<p><i>vibecBox is not VirtualBox</i></p>"
                "<p>Autor: Carlos Sánchez</p>"
                "<p>GUI de escritorio que imita a VirtualBox y ejecuta "
                "QEMU/KVM nativo, sin libvirt y sin VNC/SPICE embebido.</p>"
            )
            + self.tr("<p>Qt {qt} · Python {python}</p>").format(
                qt=QT_VERSION_STR, python=sys.version.split()[0]
            ),
        )

    # -- ciclo de vida ----------------------------------------------------- #
    @staticmethod
    def _wait_runners(runners: list[object], timeout_ms: int) -> None:
        """Espera acotada procesando eventos para que QMP pueda responder."""
        deadline = time.monotonic() + timeout_ms / 1000
        pending = [active for active in runners if active.is_running]
        while pending and time.monotonic() < deadline:
            QApplication.processEvents()
            for active in list(pending):
                if not active.is_running:
                    pending.remove(active)
                else:
                    active.wait_for_finished(_WAIT_SLICE_MS)

    def closeEvent(self, event) -> None:  # noqa: N802 (API Qt)
        self._settings.setValue("window/geometry", self.saveGeometry())
        active_runners = list(self.runners.values())
        if active_runners:
            LOG.info("Cerrando %d VM(s) en ejecución", len(active_runners))
            for active in active_runners:
                if active.is_running:
                    active.stop(graceful=True)
            self._wait_runners(active_runners, CLOSE_GRACEFUL_TIMEOUT_MS)
            for active in active_runners:
                if active.is_running:
                    LOG.warning(
                        "QEMU no se apagó a tiempo al cerrar; enviando SIGKILL."
                    )
                    active.force_kill()
            self._wait_runners(active_runners, CLOSE_KILL_TIMEOUT_MS)
            self.runners.clear()
        super().closeEvent(event)


# --------------------------------------------------------------------------- #
# Entrada
# --------------------------------------------------------------------------- #
def _check_qt_version() -> str | None:
    try:
        parts = tuple(int(part) for part in QT_VERSION_STR.split(".")[:2])
    except ValueError:
        return None
    if parts < MIN_QT_VERSION:
        return QCoreApplication.translate(
            "main",
            "Se requiere Qt {required} o superior; encontrado {found}.",
        ).format(
            required=".".join(map(str, MIN_QT_VERSION)),
            found=QT_VERSION_STR,
        )
    return None


def _log_file_path() -> Path:
    """Ruta del log persistente bajo el directorio de datos de la app."""
    return core.data_home() / LOG_FILE_NAME


def _configure_logging(verbose: bool) -> Path | None:
    """Configura consola y log rotado; devuelve la ruta del fichero o ``None``."""
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.WARNING)
    console.setFormatter(
        logging.Formatter("%(levelname)s %(name)s: %(message)s")
    )

    log_path = _log_file_path()
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=LOG_FILE_MAX_BYTES,
            backupCount=LOG_FILE_BACKUPS,
            encoding="utf-8",
        )
    except OSError as exc:
        logging.basicConfig(
            level=logging.DEBUG, handlers=[console], force=True
        )
        LOG.warning("No se pudo abrir el log en fichero: %s", exc)
        return None

    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.basicConfig(
        level=logging.DEBUG, handlers=[console, file_handler], force=True
    )
    LOG.info("Registro en %s", log_path)
    return log_path


def _parse_cli_args(
    argv: list[str] | None,
) -> tuple[argparse.Namespace, list[str]]:
    """Separa las opciones de vibecBox de los argumentos que consume Qt."""
    parser = argparse.ArgumentParser(
        prog="vibecBox",
        description="GUI de vibecBox para ejecutar QEMU/KVM nativo.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="muestra también los logs DEBUG en la consola",
    )
    return parser.parse_known_args(sys.argv[1:] if argv is None else argv)


def main(argv: list[str] | None = None) -> int:
    options, qt_args = _parse_cli_args(argv)
    _configure_logging(options.verbose)

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("vibecBox")
    app.setApplicationDisplayName("vibecBox")
    app.setStyleSheet(STYLE)

    problem = _check_qt_version()
    if problem:
        QMessageBox.critical(
            None,
            QCoreApplication.translate("main", "Versión de Qt no compatible"),
            problem,
        )
        return 2

    host = load_host_info()
    window = MainWindow(host)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
