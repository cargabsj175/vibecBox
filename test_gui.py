#!/usr/bin/env python3
"""Prueba de humo de la Etapa 2: modelo + GUI en modo offscreen.

Uso:
    .venv/bin/python test_gui.py          # sin abrir ventana real
    .venv/bin/python test_gui.py --debug

Códigos de salida:
    0 -> todo OK
    1 -> algún fallo
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

OK, WARN, FAIL = "OK", "WARN", "FAIL"
Row = tuple[str, str, str]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke test de la GUI de vibecBox.")
    parser.add_argument("--debug", action="store_true", help="logs DEBUG")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.ERROR,
        format="%(levelname)s %(name)s: %(message)s",
    )

    rows: list[Row] = []

    def check(status: str, label: str, detail: str = "") -> None:
        rows.append((status, label, detail))

    with tempfile.TemporaryDirectory(prefix="vibecbox-gui-") as tmp:
        tmp_path = Path(tmp)
        os.environ["VIBECBOX_DATA_HOME"] = str(tmp_path / "data")
        os.environ["XDG_CONFIG_HOME"] = str(tmp_path / "config")

        # Importar después de fijar el entorno: core resuelve rutas en llamada.
        import models
        import qemu
        import vibecBox_core as core

        check(OK, "Entorno aislado", str(tmp_path))

        # ---------------------------------------------------------------- #
        # 1. Modelo y validación
        # ---------------------------------------------------------------- #
        ram_max = core.get_ram_max()
        cores_max = core.get_cores_max()

        vm = models.VMConfig(name="Prueba Etapa 2", ram_mb=2048, vcpus=2, disk_gb=20)
        errors = vm.validate(ram_max_mb=ram_max, cores_max=cores_max)
        check(
            OK if not errors else FAIL,
            "VM válida",
            "sin errores" if not errors else "; ".join(errors),
        )

        bad = models.VMConfig(
            name="Mala",
            ram_mb=ram_max + 4096,
            vcpus=cores_max + 4,
            disk_gb=0,
            network="wifi",
            video="voodoo",
        )
        bad_errors = bad.validate(ram_max_mb=ram_max, cores_max=cores_max)
        check(
            OK if len(bad_errors) >= 4 else FAIL,
            "Validación rechaza",
            f"{len(bad_errors)} errores detectados",
        )

        bad_extras = models.VMConfig(
            name="Mala extra",
            sound="sb16",
            nic="wifi",
            machine="isapc",
            ssh_port=70000,
            network="bridge",
            bridge_name="br con espacios",
        )
        extras_errors = bad_extras.validate(
            ram_max_mb=ram_max, cores_max=cores_max
        )
        check(
            OK if len(extras_errors) >= 5 else FAIL,
            "Validación de sonido y red",
            f"{len(extras_errors)} errores detectados",
        )

        legacy_vm = models.VMConfig(
            name="Windows 9x", machine="pc", sound="sb16", nic="rtl8139"
        )
        check(
            OK
            if not legacy_vm.validate(ram_max_mb=ram_max, cores_max=cores_max)
            and legacy_vm.resolved_machine() == "pc"
            else FAIL,
            "VM clásica válida",
            "pc · sb16 · rtl8139",
        )

        duplicated = models.VMConfig(name="prueba etapa 2")
        dup_errors = duplicated.validate(
            ram_max_mb=ram_max,
            cores_max=cores_max,
            existing_names=["Prueba Etapa 2"],
        )
        check(
            OK if dup_errors else FAIL,
            "Nombre duplicado",
            dup_errors[0] if dup_errors else "no detectado",
        )

        bad_iso = models.VMConfig(name="ISO rota", iso_path="/no/existe.iso")
        iso_errors = bad_iso.validate(
            ram_max_mb=ram_max, cores_max=cores_max, check_paths=True
        )
        check(
            OK if iso_errors else FAIL,
            "ISO inexistente",
            iso_errors[0] if iso_errors else "no detectado",
        )

        name_helper = models.name_errors("")
        duplicate_helper = models.name_errors(
            "Prueba Etapa 2", existing_names=["prueba etapa 2"]
        )
        forbidden_helper = models.name_errors("ruta/inválida")
        check(
            OK
            if name_helper and duplicate_helper and forbidden_helper
            else FAIL,
            "Helpers de validación",
            "nombre vacío, duplicado y prohibido detectados",
        )
        check(
            OK
            if models.iso_path_errors("/no/existe.iso")
            and not models.iso_path_errors(None)
            else FAIL,
            "Helper ISO",
            "inexistente detectada; sin ISO válida",
        )

        # ---------------------------------------------------------------- #
        # 2. Persistencia
        # ---------------------------------------------------------------- #
        store = models.VMStore()
        saved = store.save(vm)
        mode = saved.stat().st_mode & 0o777
        check(
            OK if mode == 0o600 else FAIL,
            "Escritura atómica",
            f"{saved.name} modo {mode:o}",
        )

        leftovers = list(store.root.glob(".vm-*"))
        check(
            OK if not leftovers else FAIL,
            "Sin temporales",
            f"{len(leftovers)} restos",
        )

        loaded = store.get(vm.id)
        check(
            OK
            if loaded is not None
            and loaded.name == vm.name
            and loaded.ram_mb == vm.ram_mb
            and loaded.state == vm.state
            else FAIL,
            "Round-trip JSON",
            f"{loaded.name if loaded else 'no cargada'}",
        )

        # ---------------------------------------------------------------- #
        # 3. GUI offscreen
        # ---------------------------------------------------------------- #
        from PyQt6.QtCore import QT_VERSION_STR
        from PyQt6.QtWidgets import QApplication, QWizard

        import vibecBox_gui as gui

        check(OK, "Qt", QT_VERSION_STR)

        app = QApplication.instance() or QApplication([])
        host = gui.load_host_info()
        check(
            OK,
            "HostInfo",
            f"RAM {host.ram_max_mb} MB · {host.cores_max} CPUs · "
            f"KVM {'sí' if host.kvm_ok else 'no'}",
        )

        window = gui.MainWindow(host, store)
        check(
            OK if window.list.count() == 1 else FAIL,
            "Lista de VMs",
            f"{window.list.count()} elemento(s)",
        )
        check(
            OK if window.list.currentItem() is not None else FAIL,
            "Selección inicial",
            "primera VM seleccionada",
        )
        check(
            OK
            if window.log_view.isReadOnly() and window.log_dock.widget() is not None
            else FAIL,
            "Dock de logs",
            "QPlainTextEdit de solo lectura",
        )
        check(
            OK
            if window.act_start.isEnabled()
            and not window.act_stop.isEnabled()
            and not window.act_force.isEnabled()
            else FAIL,
            "Acciones en reposo",
            "iniciar sí · apagar/forzar no",
        )

        # Un estado «running» huérfano debe reconciliarse a stopped.
        stale = vm.copy_with(
            id="stale-running",
            name="VM huérfana",
            state=models.VMState.RUNNING,
        )
        store.save(stale)
        window._reconcile_states()
        check(
            OK
            if store.get(stale.id) is not None
            and store.get(stale.id).state == models.VMState.STOPPED
            else FAIL,
            "Reconciliación de estado",
            "running huérfano → stopped",
        )
        store.delete(stale.id)

        class _FakeRunner:
            is_running = True

        window.runners[vm.id] = _FakeRunner()  # type: ignore[assignment]
        window._update_actions()
        check(
            OK
            if not window.act_start.isEnabled()
            and window.act_stop.isEnabled()
            and window.act_force.isEnabled()
            and not window.act_edit.isEnabled()
            and not window.act_delete.isEnabled()
            else FAIL,
            "Acciones en ejecución",
            "apagar/forzar sí · iniciar/editar/eliminar no",
        )
        window.runners.pop(vm.id, None)
        window._update_actions()

        window._show_details(loaded)
        shown_name = window.detail_labels["name"].text()
        check(
            OK if shown_name == vm.name else FAIL,
            "Panel de detalles",
            shown_name,
        )

        # Asistente: nombre válido y duplicado
        wizard = gui.VMWizard(store, host, window)
        wizard.name_page.name_edit.setText("Otra VM")
        check(
            OK if wizard.name_page.isComplete() else FAIL,
            "Asistente nombre libre",
            "página completa",
        )
        wizard.name_page.name_edit.setText(vm.name)
        check(
            OK if not wizard.name_page.isComplete() else FAIL,
            "Asistente nombre duplicado",
            "bloqueado correctamente",
        )

        wizard.name_page.name_edit.setText("VM desde asistente")
        config = wizard._build_config()
        wizard_errors = config.validate(
            ram_max_mb=host.ram_max_mb, cores_max=host.cores_max
        )
        check(
            OK if not wizard_errors else FAIL,
            "Asistente configuración",
            f"{config.ram_mb} MB · {config.vcpus} vCPU · {config.network}",
        )

        # ---------------------------------------------------------------- #
        # 4. Validación en la página, degradación y aceptación
        # ---------------------------------------------------------------- #
        good_iso = tmp_path / "instalacion.iso"
        good_iso.write_bytes(b"")
        wrong_iso = tmp_path / "instalacion.txt"
        wrong_iso.write_bytes(b"")
        good_floppy = tmp_path / "disquete.img"
        good_floppy.write_bytes(b"\x00" * models.FLOPPY_SIZE_BYTES)
        bad_floppy = tmp_path / "disquete-corto.img"
        bad_floppy.write_bytes(b"\x00" * 10)

        page = wizard.name_page
        page.name_edit.setText("VM con ISO")
        page.iso_edit.setText("/no/existe.iso")
        check(
            OK
            if not page.isComplete() and "/no/existe.iso" in page.hint.text()
            else FAIL,
            "ISO inexistente en página",
            page.hint.text(),
        )
        page.iso_edit.setText(str(wrong_iso))
        check(
            OK
            if not page.isComplete() and "extensión" in page.hint.text()
            else FAIL,
            "ISO con extensión incorrecta",
            page.hint.text(),
        )
        page.iso_edit.setText(str(good_iso))
        check(
            OK if page.isComplete() else FAIL,
            "ISO válida en página",
            str(good_iso),
        )

        page.floppy_edit.setText(str(bad_floppy))
        check(
            OK
            if not page.isComplete() and "1,44" in page.hint.text()
            else FAIL,
            "Disquete de tamaño incorrecto",
            page.hint.text(),
        )
        page.floppy_edit.setText(str(good_floppy))
        check(
            OK if page.isComplete() else FAIL,
            "Disquete 1,44 MB válido",
            str(good_floppy),
        )

        page.iso_edit.clear()
        page.hint.setText("centinela")
        pure = page.isComplete()
        check(
            OK if pure and page.hint.text() == "centinela" else FAIL,
            "isComplete sin efectos",
            "hint intacto",
        )

        changes: list[int] = []
        page.completeChanged.connect(lambda: changes.append(1))
        page.name_edit.setText("VM con ISO renombrada")
        check(
            OK if changes and "ISO es opcional" in page.hint.text() else FAIL,
            "Hint actualizado por señal",
            page.hint.text(),
        )

        warnings: list[tuple[str, str]] = []
        original_warning = gui.QMessageBox.warning

        def fake_warning(_parent, title, text, *args, **kwargs):
            warnings.append((str(title), str(text)))
            return gui.QMessageBox.StandardButton.Ok

        gui.QMessageBox.warning = fake_warning
        try:
            page.name_edit.setText("VM aceptada")
            page.iso_edit.setText("/no/existe.iso")
            wizard.accept()
        finally:
            gui.QMessageBox.warning = original_warning
        check(
            OK
            if wizard.result_config is None
            and warnings
            and "ISO" in warnings[-1][1]
            else FAIL,
            "accept rechaza ISO rota",
            warnings[-1][1] if warnings else "sin aviso",
        )

        warnings.clear()
        gui.QMessageBox.warning = fake_warning
        try:
            page.iso_edit.clear()
            wizard.accept()
        finally:
            gui.QMessageBox.warning = original_warning
        accepted = wizard.result_config
        check(
            OK
            if accepted is not None
            and not warnings
            and store.get(accepted.id) is not None
            and accepted.floppy_path == str(good_floppy)
            else FAIL,
            "accept guarda VM válida",
            accepted.name if accepted else "no aceptada",
        )
        if accepted is not None:
            store.delete(accepted.id)

        # Edición de una VM existente.
        existing = models.VMConfig(
            name="VM existente",
            ram_mb=1536,
            vcpus=3,
            disk_gb=40,
            iso_path=str(good_iso),
            floppy_path=str(good_floppy),
            network="bridge",
            video="virtio-gpu",
            boot_order="cdrom",
        )
        store.save(existing)
        edit = gui.VMWizard(store, host, window, existing=existing)
        check(
            OK
            if edit.name_page.name_edit.text() == existing.name
            and edit.resources_page.ram_spin.value() == 1536
            and edit.resources_page.cpu_spin.value() == 3
            and edit.storage_page.disk_spin.value() == 40
            and edit.name_page.floppy_edit.text() == str(good_floppy)
            and edit.connection_page.network.currentData() == "bridge"
            and edit.connection_page.video.currentData() == "virtio-gpu"
            and edit.connection_page.boot.currentData() == "cdrom"
            else FAIL,
            "Wizard _load",
            "nombre, recursos, disco y conexión restaurados",
        )
        check(
            OK
            if edit.existing_id == existing.id and edit.name_page.isComplete()
            else FAIL,
            "Wizard _load nombre excluido",
            "el nombre propio no bloquea la edición",
        )
        rebuilt = edit._build_config()
        check(
            OK
            if rebuilt.id == existing.id
            and rebuilt.iso_path == str(good_iso)
            and rebuilt.floppy_path == str(good_floppy)
            and rebuilt.network == "bridge"
            else FAIL,
            "Wizard _build_config conserva id",
            rebuilt.id,
        )
        store.delete(existing.id)

        # Ventana de configuración con pestañas para VMs creadas.
        configured = models.VMConfig(
            name="VM configurable",
            ram_mb=1024,
            vcpus=1,
            disk_gb=8,
            floppy_path=str(good_floppy),
            network="user",
            ssh_port=2222,
            nic="e1000",
            sound="ac97",
            audio_driver="none",
        )
        store.save(configured)
        settings = gui.VMSettingsDialog(store, host, window, existing=configured)
        tab_titles = [
            settings.tabs.tabText(index)
            for index in range(settings.tabs.count())
        ]
        check(
            OK
            if tab_titles
            == ["General", "Sistema", "Almacenamiento", "Audio", "Red", "Pantalla"]
            else FAIL,
            "Configuración con pestañas",
            " · ".join(tab_titles),
        )
        check(
            OK
            if settings.name_edit.text() == configured.name
            and settings.floppy_edit.text() == str(good_floppy)
            and settings.ram_spin.value() == 1024
            and settings.cpu_spin.value() == 1
            and settings.disk_spin.value() == 8
            and settings.network_combo.currentData() == "user"
            and settings.ssh_port_spin.value() == 2222
            and settings.nic_combo.currentData() == "e1000"
            and settings.sound_combo.currentData() == "ac97"
            and settings.audio_driver_combo.currentData() == "none"
            and settings.machine_combo.currentData() == "auto"
            else FAIL,
            "Configuración _load",
            "valores restaurados",
        )
        settings.sound_combo.setCurrentIndex(
            settings.sound_combo.findData("sb16")
        )
        settings.audio_driver_combo.setCurrentIndex(
            settings.audio_driver_combo.findData("none")
        )
        settings.machine_combo.setCurrentIndex(
            settings.machine_combo.findData("pc")
        )
        settings.network_combo.setCurrentIndex(
            settings.network_combo.findData("bridge")
        )
        settings.bridge_combo.setEditText("br0")
        settings.nic_combo.setCurrentIndex(
            settings.nic_combo.findData("rtl8139")
        )
        settings.name_edit.setText("VM clásica configurada")
        settings_warnings: list[str] = []
        original_warning_settings = gui.QMessageBox.warning
        gui.QMessageBox.warning = (
            lambda _parent, _title, text, *a, **k: (
                settings_warnings.append(str(text))
                or gui.QMessageBox.StandardButton.Ok
            )
        )
        try:
            settings.accept()
        finally:
            gui.QMessageBox.warning = original_warning_settings
        saved_settings = (
            store.get(configured.id)
            if settings.result_config is not None
            else None
        )
        check(
            OK
            if saved_settings is not None
            and not settings_warnings
            and saved_settings.name == "VM clásica configurada"
            and saved_settings.sound == "sb16"
            and saved_settings.machine == "pc"
            and saved_settings.network == "bridge"
            and saved_settings.bridge_name == "br0"
            and saved_settings.ssh_port == 0
            and saved_settings.nic == "rtl8139"
            and saved_settings.floppy_path == str(good_floppy)
            else FAIL,
            "Configuración guarda cambios",
            "sb16 · pc · bridge br0 · rtl8139",
        )
        settings.deleteLater()

        invalid_settings = gui.VMSettingsDialog(
            store, host, window, existing=store.get(configured.id)
        )
        invalid_settings.sound_combo.setCurrentIndex(
            invalid_settings.sound_combo.findData("sb16")
        )
        invalid_settings.machine_combo.setCurrentIndex(
            invalid_settings.machine_combo.findData("auto")
        )
        settings_warnings.clear()
        gui.QMessageBox.warning = (
            lambda _parent, _title, text, *a, **k: (
                settings_warnings.append(str(text))
                or gui.QMessageBox.StandardButton.Ok
            )
        )
        try:
            invalid_settings.accept()
        finally:
            gui.QMessageBox.warning = original_warning_settings
        check(
            OK
            if invalid_settings.result_config is None
            and settings_warnings
            and "Sound Blaster 16" in settings_warnings[-1]
            else FAIL,
            "Configuración rechaza SB16 en q35",
            settings_warnings[-1] if settings_warnings else "sin aviso",
        )
        invalid_settings.deleteLater()
        store.delete(configured.id)

        # edit_vm usa la ventana con pestañas, no el asistente.
        opened: list[str] = []

        class _FakeSettingsDialog:
            def __init__(self, _store, _host, _parent=None, existing=None):
                opened.append(existing.id if existing else "")
                self.result_config = None

            def exec(self):
                return gui.QDialog.DialogCode.Rejected

        real_dialog_cls = gui.VMSettingsDialog
        gui.VMSettingsDialog = _FakeSettingsDialog  # type: ignore[assignment]
        try:
            window._select_id(vm.id)
            window.edit_vm()
        finally:
            gui.VMSettingsDialog = real_dialog_cls
        check(
            OK if opened == [vm.id] else FAIL,
            "edit_vm abre pestañas",
            f"VM {opened[0][:8]}" if opened else "no abrió diálogo",
        )

        # Asistente multi-arquitectura: vídeo válido por arquitectura.
        arch_wizard = gui.VMWizard(store, host, window)
        arch_page = arch_wizard.connection_page
        arch_page.arch.setCurrentIndex(arch_page.arch.findData("aarch64"))
        aarch64_videos = [
            arch_page.video.itemData(index)
            for index in range(arch_page.video.count())
        ]
        arch_wizard.name_page.name_edit.setText("VM aarch64")
        aarch64_config = arch_wizard._build_config()
        store.save(aarch64_config)
        aarch64_errors = aarch64_config.validate(
            ram_max_mb=host.effective_ram_max_mb,
            cores_max=host.effective_cores_max,
        )
        x86_wizard = gui.VMWizard(store, host, window)
        x86_page = x86_wizard.connection_page
        x86_videos = [
            x86_page.video.itemData(index)
            for index in range(x86_page.video.count())
        ]
        check(
            OK
            if x86_videos
            == ["virtio-vga", "virtio-gpu", "std", "cirrus", "vmware"]
            else FAIL,
            "Vídeos x86_64 en asistente",
            ", ".join(str(item) for item in x86_videos),
        )
        check(
            OK
            if aarch64_videos == ["virtio-gpu"]
            and aarch64_config.arch == "aarch64"
            and aarch64_config.video == "virtio-gpu"
            and not aarch64_errors
            else FAIL,
            "Asistente aarch64",
            f"vídeos={aarch64_videos} · arch={aarch64_config.arch}",
        )
        wrong_video = models.VMConfig(
            name="VM aarch64 rota", arch="aarch64", video="virtio-vga"
        )
        wrong_errors = wrong_video.validate(
            ram_max_mb=host.effective_ram_max_mb,
            cores_max=host.effective_cores_max,
        )
        check(
            OK if wrong_errors else FAIL,
            "Validación de vídeo por arquitectura",
            wrong_errors[0]
            if wrong_errors
            else "virtio-vga aceptado en aarch64",
        )
        store.delete(aarch64_config.id)

        arch_loaded = models.VMConfig(
            name="VM riscv", arch="riscv64", video="virtio-vga"
        )
        store.save(arch_loaded)
        riscv_wizard = gui.VMWizard(store, host, window, existing=arch_loaded)
        riscv_page = riscv_wizard.connection_page
        check(
            OK
            if riscv_page.arch.currentData() == "riscv64"
            and riscv_page.video.currentData() == "virtio-vga"
            else FAIL,
            "Wizard _load arquitectura",
            f"{riscv_page.arch.currentData()} · {riscv_page.video.currentData()}",
        )
        store.delete(arch_loaded.id)

        # Asistente con plantilla de SO clásico (Windows 95) y límites.
        tpl_wizard = gui.VMWizard(store, host, window)
        tpl_page = tpl_wizard.name_page
        win95_index = tpl_page.template_combo.findData("windows-95")
        tpl_page.template_combo.setCurrentIndex(win95_index)
        tpl_res = tpl_wizard.resources_page
        tpl_sto = tpl_wizard.storage_page
        tpl_con = tpl_wizard.connection_page
        expected_ram_max = min(512, host.effective_ram_max_mb)
        check(
            OK
            if win95_index >= 0
            and tpl_res.ram_spin.value() == 128
            and tpl_res.ram_spin.maximum() == expected_ram_max
            and tpl_res.cpu_spin.maximum() == 1
            and tpl_res.cpu_model.currentData() == "pentium"
            and tpl_sto.disk_spin.value() == 2
            and tpl_sto.disk_spin.maximum() == 2
            and tpl_sto.bus_combo.currentData() == "ide"
            and tpl_con.machine.currentData() == "pc"
            and tpl_con.sound.currentData() == "sb16"
            and tpl_con.nic.currentData() == "ne2k_pci"
            and tpl_con.video.currentData() == "cirrus"
            and not tpl_con.acpi_chk.isChecked()
            and not tpl_con.usb_tablet_chk.isChecked()
            and tpl_con.rtc_chk.isChecked()
            else FAIL,
            "Plantilla en asistente",
            f"RAM {tpl_res.ram_spin.value()}/{tpl_res.ram_spin.maximum()} MB · "
            f"disco {tpl_sto.disk_spin.value()}/{tpl_sto.disk_spin.maximum()} GB",
        )
        bus_items = [
            tpl_sto.bus_combo.itemData(index)
            for index in range(tpl_sto.bus_combo.count())
        ]
        check(
            OK
            if bus_items == ["virtio", "ide", "scsi", "nvme"]
            else FAIL,
            "Buses de almacenamiento",
            ", ".join(str(item) for item in bus_items),
        )
        boot_items = [
            tpl_con.boot.itemData(index)
            for index in range(tpl_con.boot.count())
        ]
        check(
            OK
            if boot_items == ["disk", "cdrom", "network", "floppy"]
            else FAIL,
            "Arranque con disquete",
            ", ".join(str(item) for item in boot_items),
        )
        dos_wizard = gui.VMWizard(store, host, window)
        dos_page = dos_wizard.name_page
        dos_index = dos_page.template_combo.findData("dos")
        dos_page.template_combo.setCurrentIndex(dos_index)
        dos_page.name_edit.setText("MS-DOS de prueba")
        dos_page.floppy_edit.setText(str(good_floppy))
        dos_config = dos_wizard._build_config()
        dos_errors = dos_config.validate(
            ram_max_mb=host.effective_ram_max_mb,
            cores_max=host.effective_cores_max,
            check_paths=True,
        )
        check(
            OK
            if dos_index >= 0
            and dos_config.template == "dos"
            and dos_config.boot_order == "floppy"
            and dos_config.floppy_path == str(good_floppy)
            and dos_wizard.connection_page.machine.currentData() == "pc"
            and not dos_errors
            else FAIL,
            "Plantilla DOS con disquete en asistente",
            "sin errores" if not dos_errors else "; ".join(dos_errors),
        )
        tpl_page.name_edit.setText("Windows 95 de prueba")
        tpl_config = tpl_wizard._build_config()
        tpl_errors = tpl_config.validate(
            ram_max_mb=host.effective_ram_max_mb,
            cores_max=host.effective_cores_max,
        )
        check(
            OK
            if tpl_config.template == "windows-95"
            and tpl_config.arch == "x86_64"
            and tpl_config.disk_bus == "ide"
            and tpl_config.cpu == "pentium"
            and not tpl_errors
            else FAIL,
            "VM desde plantilla válida",
            "sin errores" if not tpl_errors else "; ".join(tpl_errors),
        )
        store.save(tpl_config)
        tpl_settings = gui.VMSettingsDialog(
            store, host, window, existing=tpl_config
        )
        check(
            OK
            if tpl_settings.ram_spin.value() == 128
            and tpl_settings.ram_spin.maximum() == expected_ram_max
            and tpl_settings.disk_spin.maximum() == 2
            and tpl_settings.cpu_spin.maximum() == 1
            and tpl_settings.cpu_combo.currentData() == "pentium"
            and tpl_settings.disk_bus_combo.currentData() == "ide"
            and tpl_settings.machine_combo.currentData() == "pc"
            and tpl_settings.video_combo.currentData() == "cirrus"
            and not tpl_settings.acpi_cb.isChecked()
            and not tpl_settings.usb_tablet_cb.isChecked()
            and tpl_settings.rtc_cb.isChecked()
            else FAIL,
            "Límites de plantilla en configuración",
            f"RAM máx {tpl_settings.ram_spin.maximum()} MB · "
            f"disco máx {tpl_settings.disk_spin.maximum()} GB",
        )
        tpl_settings.deleteLater()
        store.delete(tpl_config.id)

        # Un plan inválido no debe escapar del slot ni dejar disco creado.
        broken_host = gui.HostInfo(
            ram_max_mb=4096,
            cores_max=2,
            kvm_ok=False,
            qemu_path=None,
            qemu_version=None,
            img_version=None,
            display=core.DisplaySupport(frozenset({"gtk"}), True),
        )
        broken_window = gui.MainWindow(broken_host, store)
        broken_vm = models.VMConfig(name="VM con vídeo roto", video="qxl")
        store.save(broken_vm)
        broken_window.refresh()
        broken_window._select_id(broken_vm.id)
        critical_calls: list[str] = []
        original_critical = gui.QMessageBox.critical

        def fake_critical(_parent, _title, text, *args, **kwargs):
            critical_calls.append(str(text))
            return gui.QMessageBox.StandardButton.Ok

        gui.QMessageBox.critical = fake_critical
        escaped: Exception | None = None
        try:
            broken_window.start_vm()
        except Exception as exc:  # noqa: BLE001 - el test comprueba que no ocurra
            escaped = exc
        finally:
            gui.QMessageBox.critical = original_critical
        check(
            OK
            if escaped is None
            and critical_calls
            and broken_vm.id not in broken_window.runners
            and not broken_vm.resolved_disk_path().exists()
            else FAIL,
            "Fallo al iniciar no rompe la GUI",
            critical_calls[-1] if critical_calls else f"excepción: {escaped}",
        )
        store.delete(broken_vm.id)
        broken_window.deleteLater()

        # Crear imagen desde partición (backend simulado) y VM asociada.
        fake_device = qemu.BlockDevice(
            name="sda1",
            path="/dev/sda1",
            size_bytes=2 * 1024**3,
            is_partition=True,
            readable=True,
            model="Disco de prueba",
        )
        original_import = qemu.import_disk_image
        imported_calls: list[tuple[str, str]] = []

        def fake_import(source, destination, **kwargs):
            imported_calls.append((str(source), str(destination)))
            target = Path(destination)
            target.parent.mkdir(parents=True, exist_ok=True)
            qemu.create_disk(
                models.VMConfig(name="fake", disk_path=str(target), disk_gb=1)
            )
            return target

        notices: list[str] = []
        original_info = gui.QMessageBox.information
        gui.QMessageBox.information = (
            lambda _parent, _title, text, *a, **k: (
                notices.append(str(text))
                or gui.QMessageBox.StandardButton.Ok
            )
        )
        gui.QMessageBox.critical = (
            lambda _parent, _title, text, *a, **k: (
                critical_calls.append(str(text))
                or gui.QMessageBox.StandardButton.Ok
            )
        )
        qemu.import_disk_image = fake_import
        try:
            imported_path = tmp_path / "importada.qcow2"
            import_dialog = gui.ImportDiskDialog(
                store, host, window, devices=[fake_device]
            )
            import_dialog.destination_edit.setText(str(imported_path))
            import_dialog.name_edit.setText("VM importada")
            import_dialog.accept()
            worker = import_dialog._worker
            if worker is not None:
                worker.wait(60000)
            for _ in range(300):
                app.processEvents()
                if import_dialog.result_vm is not None:
                    break
                time.sleep(0.01)
            imported_vm = import_dialog.result_vm
            check(
                OK
                if imported_vm is not None
                and imported_vm.name == "VM importada"
                and imported_vm.disk_path == str(imported_path)
                and imported_vm.disk_gb == 1
                and store.get(imported_vm.id) is not None
                and imported_calls == [("/dev/sda1", str(imported_path))]
                and notices
                else FAIL,
                "Importar imagen desde partición",
                f"{imported_vm.name} · {imported_vm.disk_gb} GB"
                if imported_vm
                else "sin VM",
            )
            if imported_vm is not None:
                store.delete(imported_vm.id)
            import_dialog.deleteLater()

            # Un fallo del backend se muestra y el diálogo sigue vivo.
            failing_device = qemu.BlockDevice(
                name="sda2",
                path="/dev/sda2",
                size_bytes=1024,
                is_partition=True,
                readable=True,
            )

            def failing_import(source, destination, **kwargs):
                raise qemu.DiskError("fallo simulado")

            qemu.import_disk_image = failing_import
            critical_calls.clear()
            error_dialog = gui.ImportDiskDialog(
                store, host, window, devices=[failing_device]
            )
            error_dialog.destination_edit.setText(str(tmp_path / "error.qcow2"))
            error_dialog.name_edit.setText("VM con error")
            error_dialog.accept()
            error_worker = error_dialog._worker
            if error_worker is not None:
                error_worker.wait(60000)
            for _ in range(300):
                app.processEvents()
                if critical_calls:
                    break
                time.sleep(0.01)
            check(
                OK
                if critical_calls
                and error_dialog.result_vm is None
                and error_dialog.buttons.isEnabled()
                else FAIL,
                "Importar: error mostrado",
                critical_calls[-1] if critical_calls else "sin aviso",
            )
            error_dialog.reject()
            error_dialog.deleteLater()
        finally:
            qemu.import_disk_image = original_import
            gui.QMessageBox.information = original_info
            gui.QMessageBox.critical = original_critical

        unreadable = qemu.BlockDevice(
            name="sda3",
            path="/dev/sda3",
            size_bytes=1024,
            is_partition=True,
            readable=False,
        )
        readonly_dialog = gui.ImportDiskDialog(
            store, host, window, devices=[unreadable]
        )
        readonly_dialog.destination_edit.setText(str(tmp_path / "ro.qcow2"))
        readonly_errors = readonly_dialog._errors()
        check(
            OK
            if any("permiso de lectura" in error for error in readonly_errors)
            else FAIL,
            "Importar: origen sin permiso",
            readonly_errors[0] if readonly_errors else "sin error",
        )
        readonly_dialog.deleteLater()

        # Instantáneas y clonado en la GUI.
        snap_vm_cfg = models.VMConfig(
            name="VM con instantáneas",
            disk_gb=1,
            disk_path=str(tmp_path / "snap-vm.qcow2"),
        )
        qemu.create_disk(snap_vm_cfg)
        store.save(snap_vm_cfg)

        def wait_dialog(dialog, predicate, timeout_steps: int = 400) -> None:
            worker = getattr(dialog, "_worker", None)
            if worker is not None:
                worker.wait(60000)
            for _ in range(timeout_steps):
                app.processEvents()
                if predicate():
                    break
                time.sleep(0.01)

        snap_dialog = gui.SnapshotsDialog(
            store, host, window, existing=snap_vm_cfg
        )
        check(
            OK
            if snap_dialog.list.count() == 0
            and snap_dialog.create_button.isEnabled()
            and not snap_dialog.restore_button.isEnabled()
            and not snap_dialog.delete_button.isEnabled()
            else FAIL,
            "Instantáneas: diálogo inicial",
            "sin instantáneas",
        )
        snap_dialog.name_edit.setText("base")
        snap_dialog._create_snapshot()
        wait_dialog(
            snap_dialog,
            lambda: not snap_dialog._busy and snap_dialog.list.count() == 1,
        )
        created_names = [item.name for item in snap_dialog._snapshots]
        check(
            OK
            if created_names == ["base"]
            and snap_dialog.name_edit.text() == ""
            and [
                item.name
                for item in qemu.list_snapshots(snap_vm_cfg.resolved_disk_path())
            ]
            == ["base"]
            else FAIL,
            "Instantáneas: crear desde GUI",
            ", ".join(created_names) or "ninguna",
        )

        warnings: list[str] = []
        original_warning_gui = gui.QMessageBox.warning
        gui.QMessageBox.warning = (
            lambda _parent, _title, text, *a, **k: (
                warnings.append(str(text))
                or gui.QMessageBox.StandardButton.Ok
            )
        )
        try:
            snap_dialog.name_edit.setText("base")
            snap_dialog._create_snapshot()
        finally:
            gui.QMessageBox.warning = original_warning_gui
        check(
            OK
            if warnings
            and "Ya existe una instantánea" in warnings[-1]
            and snap_dialog.list.count() == 1
            else FAIL,
            "Instantáneas: nombre duplicado rechazado",
            warnings[-1] if warnings else "sin aviso",
        )
        snap_dialog.list.setCurrentRow(0)
        check(
            OK
            if snap_dialog.restore_button.isEnabled()
            and snap_dialog.delete_button.isEnabled()
            else FAIL,
            "Instantáneas: botones con selección",
            "restaurar y eliminar activos",
        )

        original_question = gui.QMessageBox.question
        gui.QMessageBox.question = (
            lambda *a, **k: gui.QMessageBox.StandardButton.Yes
        )
        original_save_dialog = gui.QFileDialog.getSaveFileName
        original_open_dialog = gui.QFileDialog.getOpenFileName
        backup_path = tmp_path / "copia-gui.qcow2"
        gui.QFileDialog.getSaveFileName = (
            lambda *a, **k: (str(backup_path), "")
        )
        try:
            snap_dialog._backup_disk()
            wait_dialog(
                snap_dialog,
                lambda: not snap_dialog._busy
                and "Copia guardada" in snap_dialog.hint.text(),
            )
            backup_ok = (
                backup_path.is_file()
                and backup_path.read_bytes()[:4] == qemu.QCOW2_MAGIC
            )
            gui.QFileDialog.getOpenFileName = (
                lambda *a, **k: (str(backup_path), "")
            )
            snap_dialog._restore_backup()
            wait_dialog(
                snap_dialog,
                lambda: not snap_dialog._busy
                and "Disco restaurado" in snap_dialog.hint.text(),
            )
            restore_ok = "Disco restaurado" in snap_dialog.hint.text()
            snap_dialog._restore_snapshot()
            wait_dialog(snap_dialog, lambda: not snap_dialog._busy)
            snap_dialog.list.setCurrentRow(0)
            snap_dialog._delete_snapshot()
            wait_dialog(snap_dialog, lambda: not snap_dialog._busy)
            deleted_ok = (
                not snap_dialog._snapshots
                and snap_dialog.list.count() == 0
                and not qemu.list_snapshots(snap_vm_cfg.resolved_disk_path())
            )
        finally:
            gui.QMessageBox.question = original_question
            gui.QFileDialog.getSaveFileName = original_save_dialog
            gui.QFileDialog.getOpenFileName = original_open_dialog
        check(
            OK if backup_ok and restore_ok and deleted_ok else FAIL,
            "Instantáneas: copia externa y restaurar",
            "copia guardada, disco restaurado e instantánea eliminada",
        )
        snap_dialog.deleteLater()

        clone_dialog = gui.CloneVMDialog(
            store, host, window, existing=snap_vm_cfg
        )
        clone_dialog.name_edit.setText("VM clonada GUI")
        clone_dest = tmp_path / "clon-gui.qcow2"
        clone_dialog.destination_edit.setText(str(clone_dest))
        clone_dialog._destination_edited(str(clone_dest))
        clone_dialog.accept()
        wait_dialog(clone_dialog, lambda: clone_dialog.result_vm is not None)
        cloned_vm = clone_dialog.result_vm
        check(
            OK
            if cloned_vm is not None
            and cloned_vm.name == "VM clonada GUI"
            and cloned_vm.id != snap_vm_cfg.id
            and store.get(cloned_vm.id) is not None
            and clone_dest.is_file()
            and clone_dest.read_bytes()[:4] == qemu.QCOW2_MAGIC
            else FAIL,
            "Clonar VM desde GUI",
            f"{cloned_vm.name} · {cloned_vm.id[:8]}"
            if cloned_vm
            else "sin VM",
        )
        clone_dialog.deleteLater()

        invalid_clone = gui.CloneVMDialog(
            store, host, window, existing=snap_vm_cfg
        )
        invalid_clone.name_edit.setText("VM clonada GUI")
        invalid_clone.destination_edit.setText(str(clone_dest))
        invalid_clone._destination_edited(str(clone_dest))
        clone_errors = invalid_clone._errors()
        check(
            OK
            if any("Ya existe una VM" in error for error in clone_errors)
            and any("ya existe" in error for error in clone_errors)
            else FAIL,
            "Clonar: validación en diálogo",
            f"{len(clone_errors)} error(es)",
        )
        invalid_clone.deleteLater()

        opened_snapshots: list[str] = []
        opened_clones: list[str] = []

        class _FakeSnapshotsDialog:
            def __init__(self, _store, _host, _parent=None, existing=None):
                opened_snapshots.append(existing.id if existing else "")

            def exec(self):
                return gui.QDialog.DialogCode.Rejected

        class _FakeCloneDialog:
            def __init__(self, _store, _host, _parent=None, existing=None):
                opened_clones.append(existing.id if existing else "")
                self.result_vm = None

            def exec(self):
                return gui.QDialog.DialogCode.Rejected

        real_snapshots_cls = gui.SnapshotsDialog
        real_clone_cls = gui.CloneVMDialog
        gui.SnapshotsDialog = _FakeSnapshotsDialog  # type: ignore[assignment]
        gui.CloneVMDialog = _FakeCloneDialog  # type: ignore[assignment]
        try:
            window.refresh()
            window._select_id(snap_vm_cfg.id)
            actions_enabled = (
                window.act_snapshots.isEnabled()
                and window.act_clone.isEnabled()
            )
            window.snapshots_vm()
            window.clone_vm()
        finally:
            gui.SnapshotsDialog = real_snapshots_cls
            gui.CloneVMDialog = real_clone_cls
        check(
            OK
            if actions_enabled
            and opened_snapshots == [snap_vm_cfg.id]
            and opened_clones == [snap_vm_cfg.id]
            else FAIL,
            "Acciones de instantáneas y clonado",
            "menú abre los diálogos de la VM",
        )
        if cloned_vm is not None:
            store.delete(cloned_vm.id)
        store.delete(snap_vm_cfg.id)

        # Host con capacidades degradadas.
        degraded_host = gui.HostInfo(
            ram_max_mb=0,
            cores_max=0,
            kvm_ok=False,
            qemu_path=None,
            qemu_version=None,
            img_version=None,
            display=None,
            ram_error="MemTotal ilegible en /proc/meminfo",
        )
        degraded = gui.VMWizard(store, degraded_host, window)
        resources = degraded.resources_page
        check(
            OK
            if resources.ram_spin.minimum() <= resources.ram_spin.maximum()
            and resources.ram_spin.maximum() == gui.DEFAULT_RAM_MAX_MB
            and resources.cpu_spin.minimum() <= resources.cpu_spin.maximum()
            and resources.cpu_spin.maximum() == 1
            else FAIL,
            "Recursos degradados",
            f"RAM máx {resources.ram_spin.maximum()} MB · "
            f"CPU máx {resources.cpu_spin.maximum()}",
        )
        check(
            OK
            if resources.warning is not None
            and "MemTotal" in resources.warning.text()
            else FAIL,
            "Aviso de degradación",
            resources.warning.text() if resources.warning else "sin aviso",
        )
        degraded._load(models.VMConfig(name="VM degradada", ram_mb=2048, vcpus=4))
        check(
            OK
            if resources.ram_spin.value() == 2048
            and resources.cpu_spin.value() == 1
            else FAIL,
            "Recursos degradados en _load",
            f"{resources.ram_spin.value()} MB · "
            f"{resources.cpu_spin.value()} vCPU",
        )

        degraded_warnings: list[str] = []
        gui.QMessageBox.warning = (
            lambda _parent, _title, text, *args, **kwargs: (
                degraded_warnings.append(str(text))
                or gui.QMessageBox.StandardButton.Ok
            )
        )
        try:
            degraded.name_page.name_edit.setText("VM host degradado")
            degraded.accept()
        finally:
            gui.QMessageBox.warning = original_warning
        degraded_config = degraded.result_config
        check(
            OK
            if degraded_config is not None
            and not degraded_warnings
            and store.get(degraded_config.id) is not None
            else FAIL,
            "accept con host degradado",
            degraded_config.name if degraded_config else "no aceptada",
        )
        if degraded_config is not None:
            store.delete(degraded_config.id)

        # Diagnóstico reutilizando environment_snapshot().
        snapshot = {
            "app": "vibecBox",
            "python": "3.14.0",
            "platform": "Linux-de-prueba",
            "bin_dir": str(tmp_path / "bin"),
            "bin_dir_exists": False,
            "kvm": core.KvmStatus("/dev/kvm", True, True, True, True, "kvm"),
            "ram_max_mb": 8192,
            "cores_max": 4,
            "binaries": {
                core.QEMU_SYSTEM: core.BinaryStatus(
                    core.QEMU_SYSTEM,
                    "/usr/bin/qemu-system-x86_64",
                    "PATH",
                    "QEMU emulator version 11.0.0",
                ),
                core.QEMU_IMG: core.BinaryStatus(
                    core.QEMU_IMG, None, "missing", None
                ),
            },
            "qemu_display": core.DisplaySupport(
                frozenset({"gtk", "sdl"}), True
            ),
        }
        dialog = gui.DiagnosticsDialog(host, window, snapshot=snapshot)
        check(
            OK
            if "8192 MB" in dialog.report_text
            and "/dev/kvm" in dialog.report_text
            and "gtk" in dialog.report_text
            and "11.0.0" in dialog.report_text
            and dialog.copy_button is not None
            else FAIL,
            "Diagnóstico con snapshot",
            "RAM, KVM, vídeo y versión presentes",
        )
        dialog._copy()
        check(
            OK
            if QApplication.clipboard().text() == dialog.report_text
            else FAIL,
            "Diagnóstico copiar",
            f"{len(dialog.report_text)} caracteres",
        )

        degraded_snapshot = dict(snapshot)
        degraded_snapshot["ram_max_mb"] = None
        degraded_snapshot["qemu_display"] = None
        degraded_dialog = gui.DiagnosticsDialog(
            degraded_host, window, snapshot=degraded_snapshot
        )
        check(
            OK
            if "no disponible" in degraded_dialog.report_text
            and "MemTotal ilegible" in degraded_dialog.report_text
            else FAIL,
            "Diagnóstico degradado",
            "RAM no disponible con aviso",
        )
        dialog.deleteLater()
        degraded_dialog.deleteLater()

        # Cierre ordenado: QMP/SIGTERM antes de SIGKILL.
        from PyQt6.QtGui import QCloseEvent

        events: list[tuple[str, object]] = []

        class _FakeClosingRunner:
            def __init__(self, stops: bool) -> None:
                self.stops = stops
                self.running = True
                self.killed = False

            @property
            def is_running(self) -> bool:
                return self.running

            def stop(self, *, graceful: bool = True) -> None:
                events.append(("stop", graceful))

            def wait_for_finished(self, timeout_ms: int = 3000) -> bool:
                events.append(("wait", timeout_ms))
                if self.stops and not self.killed:
                    self.running = False
                return True

            def force_kill(self) -> None:
                events.append(("kill", self.stops))
                self.killed = True
                self.running = False

        close_window = gui.MainWindow(host, store)
        close_window.runners = {
            "graceful": _FakeClosingRunner(True),
            "stubborn": _FakeClosingRunner(False),
        }
        old_grace = gui.CLOSE_GRACEFUL_TIMEOUT_MS
        old_kill = gui.CLOSE_KILL_TIMEOUT_MS
        gui.CLOSE_GRACEFUL_TIMEOUT_MS = 150
        gui.CLOSE_KILL_TIMEOUT_MS = 150
        try:
            close_window.closeEvent(QCloseEvent())
        finally:
            gui.CLOSE_GRACEFUL_TIMEOUT_MS = old_grace
            gui.CLOSE_KILL_TIMEOUT_MS = old_kill
        stops = [event for event in events if event[0] == "stop"]
        kills = [event for event in events if event[0] == "kill"]
        kill_index = (
            events.index(("kill", False))
            if ("kill", False) in events
            else len(events)
        )
        check(
            OK
            if len(stops) == 2
            and all(event[1] is True for event in stops)
            and len(kills) == 1
            and kills[0][1] is False
            and ("wait", gui._WAIT_SLICE_MS) in events[:kill_index]
            and not close_window.runners
            else FAIL,
            "closeEvent ordenado",
            f"{len(stops)} stop · {len(kills)} SIGKILL",
        )
        close_window.deleteLater()

        # CLI y logging persistente.
        log_path = gui._log_file_path()
        options, qt_args = gui._parse_cli_args(
            ["-v", "-platform", "offscreen"]
        )
        check(
            OK
            if options.verbose
            and qt_args == ["-platform", "offscreen"]
            and log_path.parent == core.data_home()
            else FAIL,
            "CLI y ruta de log",
            str(log_path),
        )
        configured = gui._configure_logging(False)
        check(
            OK
            if configured is not None and configured.exists()
            else FAIL,
            "Log a fichero",
            str(configured),
        )

        # Eliminar VM borra el disco y las copias externas por defecto.
        del_vm = models.VMConfig(
            name="VM a eliminar",
            disk_gb=1,
            disk_path=str(tmp_path / "del-vm.qcow2"),
        )
        del_disk = qemu.create_disk(del_vm)
        del_snap_dir = core.data_home() / "snapshots"
        del_snap_dir.mkdir(parents=True, exist_ok=True)
        del_backup = del_snap_dir / f"{del_vm.slug}-20260101-000000.qcow2"
        del_backup.write_bytes(b"copia")
        store.save(del_vm)
        window.refresh()
        window._select_id(del_vm.id)
        original_question_del = gui.QMessageBox.question
        gui.QMessageBox.question = (
            lambda *a, **k: gui.QMessageBox.StandardButton.No
        )
        try:
            window.delete_vm()
        finally:
            gui.QMessageBox.question = original_question_del
        kept_on_no = del_disk.exists() and store.get(del_vm.id) is not None
        gui.QMessageBox.question = (
            lambda *a, **k: gui.QMessageBox.StandardButton.Yes
        )
        try:
            window.delete_vm()
        finally:
            gui.QMessageBox.question = original_question_del
        check(
            OK
            if kept_on_no
            and not del_disk.exists()
            and not del_backup.exists()
            and store.get(del_vm.id) is None
            else FAIL,
            "Eliminar VM borra archivos",
            "disco y copia externa borrados",
        )

        deleted = app is not None
        store.delete(vm.id)
        window.refresh()
        check(
            OK if deleted and window.list.count() == 0 else FAIL,
            "Eliminar y refrescar",
            f"{window.list.count()} elemento(s)",
        )

        window.close()
        app.processEvents()

    # -------------------------------------------------------------------- #
    # Informe
    # -------------------------------------------------------------------- #
    width = max(len(label) for _, label, _ in rows) + 2
    line = "=" * 84
    print(line)
    print("vibecBox :: test_gui — modelo y GUI en modo offscreen")
    print(line)
    for status, label, detail in rows:
        print(f"[{status:<4}] {label:<{width}} {detail}")
    print("-" * 84)

    counts = {s: sum(1 for row in rows if row[0] == s) for s in (OK, WARN, FAIL)}
    print(f"Resultado: {counts[OK]} OK · {counts[WARN]} WARN · {counts[FAIL]} FAIL")
    return 1 if counts[FAIL] else 0


if __name__ == "__main__":
    raise SystemExit(main())
