#!/usr/bin/env python3
"""Construcción de la línea de QEMU y gestión de discos (Etapa 3).

Este módulo es backend puro: no importa PyQt6, no abre ventanas y no lanza la
VM. Solo:

  * traduce ``VMConfig`` a argumentos de ``qemu-system-x86_64`` (``BuildPlan``);
  * crea y describe discos qcow2 con ``qemu-img``.

El lanzamiento real con ``QProcess`` pertenece a la Etapa 4.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Final, Iterable

import models
import vibecBox_core as core

LOG = logging.getLogger(__name__)

DISK_TIMEOUT_S: Final[float] = 120.0
IMPORT_TIMEOUT_S: Final[float] = 6 * 3600.0
SNAPSHOT_TIMEOUT_S: Final[float] = 6 * 3600.0
SNAPSHOT_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
)
QCOW2_MAGIC: Final[bytes] = b"QFI\xfb"
BLOCK_SECTOR_BYTES: Final[int] = 512
# Dispositivos que no son discos ni particiones reales para importar.
SKIPPED_BLOCK_PREFIXES: Final[tuple[str, ...]] = ("loop", "ram", "zram", "sr", "nbd")
BOOT_CODES: Final[dict[str, str]] = {
    "disk": "c",
    "cdrom": "d",
    "network": "n",
    # a = disquete, c = disco: arranca del .img si está conectado y, si no,
    # pasa al disco duro.
    "floppy": "ac",
}

# Máquina QEMU por arquitectura de invitado.
MACHINE_BY_ARCH: Final[dict[str, str]] = {
    "x86_64": "q35",
    "aarch64": "virt",
    "riscv64": "virt",
}

# Nombres reales de dispositivo por modelo lógico del modelo de datos.
# (qxl no se ofrece: este QEMU no lo compila; se comprueba con -device help.
#  En aarch64 virt no existe virtio-vga; el dispositivo de vídeo es
#  virtio-gpu-pci.)
VIDEO_DEVICES_BY_ARCH: Final[dict[str, dict[str, str]]] = {
    "x86_64": {
        "virtio-vga": "virtio-vga",
        "virtio-gpu": "virtio-gpu",
        "std": "VGA",
        "cirrus": "cirrus-vga",
        "vmware": "vmware-svga",
    },
    "aarch64": {"virtio-gpu": "virtio-gpu-pci"},
    "riscv64": {"virtio-vga": "virtio-vga", "virtio-gpu": "virtio-gpu-pci"},
}
VIDEO_DEVICES: Final[dict[str, str]] = VIDEO_DEVICES_BY_ARCH["x86_64"]

# Firmware de arranque para las máquinas virt.
AARCH64_FIRMWARE_NAME: Final[str] = "edk2-aarch64-code.fd"
AARCH64_FIRMWARE_PATHS: Final[tuple[str, ...]] = (
    "/usr/share/qemu/edk2-aarch64-code.fd",
    "/usr/share/edk2/aarch64/QEMU_EFI.fd",
    "/usr/share/qemu-efi-aarch64/QEMU_EFI.fd",
    "/usr/share/AAVMF/AAVMF_CODE.fd",
)
AARCH64_FIRMWARE_DESCRIPTOR: Final[str] = "60-edk2-aarch64.json"
RISCV64_OPENSBI_NAME: Final[str] = "opensbi-riscv64-generic-fw_dynamic.bin"

NETWORK_BRIDGE: Final[str] = os.environ.get("VIBECBOX_BRIDGE", "br0").strip() or "br0"

# Nombres reales de dispositivo para cada modelo de tarjeta de red.
NIC_DEVICES: Final[dict[str, str]] = {
    "virtio-net": "virtio-net-pci",
    "e1000": "e1000",
    "rtl8139": "rtl8139",
    "ne2k_pci": "ne2k_pci",
}
# Tarjetas de sonido soportadas (la Sound Blaster 16 es ISA y solo x86_64).
SOUND_DEVICES: Final[dict[str, str]] = {
    "ac97": "AC97",
    "es1370": "ES1370",
    "sb16": "sb16",
}
SOUND_DEVICES_BY_ARCH: Final[dict[str, dict[str, str]]] = {
    "x86_64": {**SOUND_DEVICES, "sb16": "sb16"},
    "aarch64": {"ac97": "AC97", "es1370": "ES1370"},
    "riscv64": {"ac97": "AC97", "es1370": "ES1370"},
}
AUDIO_DRIVERS: Final[tuple[str, ...]] = (
    "none",
    "alsa",
    "dbus",
    "jack",
    "oss",
    "pipewire",
    "sdl",
)


class QemuConfigError(core.VibecBoxError):
    """La configuración de la VM no se puede traducir a argumentos válidos."""


class DiskError(core.VibecBoxError):
    """Fallo al crear o inspeccionar un disco con qemu-img."""


@dataclass(frozen=True)
class BuildPlan:
    """Plan de arranque reproducible y auditable, sin ejecutarlo."""

    program: str
    args: tuple[str, ...]
    accel: str
    warnings: tuple[str, ...] = field(default_factory=tuple)
    data_dir: str | None = None

    def command(self) -> list[str]:
        return [self.program, *self.args]

    def preview(self) -> str:
        """Línea lista para copiar/pegar, con quoting seguro."""
        return shlex.join(self.command())


# --------------------------------------------------------------------------- #
# Datos de runtime (BIOS/keymaps)
# --------------------------------------------------------------------------- #
def find_data_dir(
    qemu_path: str, *, explicit: str | Path | None = None
) -> Path | None:
    """Localiza ``share/qemu``; ``None`` si QEMU debe usar su prefijo compilado."""
    if explicit:
        return Path(explicit).expanduser()

    env = os.environ.get("VIBECBOX_QEMU_DATA", "").strip()
    if env:
        return Path(env).expanduser()

    try:
        program = Path(qemu_path).resolve()
    except OSError:
        return None

    candidates = [
        program.parent.parent / "share" / "qemu",  # layout gestionado (bin/../share)
        Path("/usr/share/qemu"),
        Path("/usr/local/share/qemu"),
    ]
    for candidate in candidates:
        if (candidate / "bios.bin").is_file() or (candidate / "bios-256k.bin").is_file():
            return candidate
    return None


def _is_managed(program: str) -> bool:
    try:
        return Path(program).resolve().is_relative_to(core.bin_dir().resolve())
    except (OSError, ValueError):
        return False


def find_aarch64_firmware(
    data_dir: str | Path | None = None,
) -> Path | None:
    """Firmware UEFI para invitados aarch64, o ``None`` si no aparece.

    Orden: variable de entorno, directorio de datos de QEMU y rutas de distro.
    """
    env = os.environ.get("VIBECBOX_AARCH64_FIRMWARE", "").strip()
    if env:
        return Path(env).expanduser()

    candidates: list[Path] = []
    if data_dir is not None:
        candidates.append(Path(data_dir) / AARCH64_FIRMWARE_NAME)
    candidates.extend(Path(item) for item in AARCH64_FIRMWARE_PATHS)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _has_firmware_descriptor(
    data_dir: str | Path | None, descriptor: str
) -> bool:
    """True si QEMU puede cargar el firmware por descriptor (60-edk2-*.json)."""
    if data_dir is None:
        return False
    return (Path(data_dir) / "firmware" / descriptor).is_file()


# --------------------------------------------------------------------------- #
# Argumentos
# --------------------------------------------------------------------------- #
def default_audio_driver() -> str:
    """Salida de audio del host: entorno, PipeWire, ALSA o silencio.

    Devuelve ``none`` si el host no tiene servidor de audio: el invitado
    detecta la tarjeta, pero no suena (evita errores de arranque).
    """
    env = os.environ.get("VIBECBOX_AUDIO_DRIVER", "").strip()
    if env:
        return env
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime and (Path(runtime) / "pipewire-0").exists():
        return "pipewire"
    if Path("/dev/snd").is_dir():
        return "alsa"
    return "none"


def list_bridges(sysfs: str | Path = "/sys/class/net") -> list[str]:
    """Puentes de red del host visibles en sysfs (para el modo puente)."""
    root = Path(sysfs)
    if not root.is_dir():
        return []
    bridges: list[str] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        try:
            if (entry / "bridge").is_dir():
                bridges.append(entry.name)
        except OSError:
            continue
    return bridges


def _escape(value: object) -> str:
    """Escapa comas para subopciones de QEMU (``file=a,,b``)."""
    return str(value).replace(",", ",,")


def plan_launch(
    vm: models.VMConfig,
    *,
    qemu_path: str | None = None,
    kvm_available: bool | None = None,
    display: str | None = None,
    data_dir: str | Path | None = None,
    check_disk: bool = True,
    usb_tablet: bool = True,
    qmp_socket: str | Path | None = None,
    audio_driver: str | None = None,
) -> BuildPlan:
    """Construye el plan de arranque con VirtIO y KVM (o TCG avisado)."""
    if not vm.name.strip():
        raise QemuConfigError("La VM necesita un nombre.")
    if vm.ram_mb <= 0:
        raise QemuConfigError("La RAM debe ser mayor que cero.")
    if vm.vcpus <= 0:
        raise QemuConfigError("Las vCPUs deben ser mayores que cero.")
    if vm.disk_gb <= 0:
        raise QemuConfigError("El disco debe ser mayor que cero.")
    if vm.boot_order not in BOOT_CODES:
        raise QemuConfigError(f"Orden de arranque inválido: {vm.boot_order!r}")
    arch = vm.arch
    if arch not in MACHINE_BY_ARCH:
        raise QemuConfigError(f"Arquitectura no soportada: {arch!r}")
    video_devices = VIDEO_DEVICES_BY_ARCH[arch]
    if vm.video not in video_devices:
        raise QemuConfigError(
            f"Modelo de vídeo no soportado para {arch}: {vm.video!r}"
        )
    machine = vm.resolved_machine()
    if machine not in models.MACHINES_BY_ARCH.get(arch, ()):
        raise QemuConfigError(
            f"Máquina no soportada para {arch}: {vm.machine!r}"
        )
    if vm.network not in models.NETWORK_MODES:
        raise QemuConfigError(f"Red no soportada: {vm.network!r}")
    if vm.nic not in NIC_DEVICES:
        raise QemuConfigError(f"Tarjeta de red no soportada: {vm.nic!r}")
    if vm.ssh_port and not 0 < vm.ssh_port <= 65535:
        raise QemuConfigError(
            f"Puerto SSH inválido: {vm.ssh_port!r} (1-65535)"
        )
    if vm.sound not in models.SOUND_MODELS:
        raise QemuConfigError(f"Sonido no soportado: {vm.sound!r}")
    if vm.sound == "sb16" and (arch != "x86_64" or machine != "pc"):
        raise QemuConfigError(
            "Sound Blaster 16 (ISA) necesita x86_64 y la máquina «pc» (i440FX)."
        )
    if vm.disk_bus not in models.DISK_BUSES:
        raise QemuConfigError(f"Bus de disco no soportado: {vm.disk_bus!r}")
    if vm.disk_bus == "ide" and arch != "x86_64":
        raise QemuConfigError(
            "El bus de disco IDE solo está disponible en x86_64."
        )
    if vm.floppy_path and arch != "x86_64":
        raise QemuConfigError(
            "La disquetera solo está disponible en x86_64."
        )
    if vm.cpu not in models.CPU_MODELS:
        raise QemuConfigError(f"CPU no soportada: {vm.cpu!r}")
    if vm.cpu != "auto" and arch != "x86_64":
        raise QemuConfigError(
            f"La CPU clásica {vm.cpu!r} solo está disponible en x86_64."
        )

    program = qemu_path or core.require_binary(core.qemu_binary_for(arch))
    managed = _is_managed(program)
    resolved_data = find_data_dir(program, explicit=data_dir)

    host_arch = core.host_arch()
    kvm_host = core.check_kvm() if kvm_available is None else kvm_available
    # Las CPU clásicas (486/Pentium) se emulan con TCG; KVM no las acelera.
    classic_cpu = vm.cpu != "auto"
    # KVM solo acelera invitados de la misma arquitectura que el host.
    kvm = bool(kvm_host) and arch == host_arch and not classic_cpu
    warnings: list[str] = []

    machine_arg = machine
    if arch == "x86_64" and not vm.acpi:
        # QEMU moderno quitó -no-acpi: ahora es una propiedad de la máquina.
        machine_arg = f"{machine},acpi=off"

    accel = "kvm" if kvm else "tcg"
    args: list[str] = [
        "-name",
        vm.name,
        "-machine",
        machine_arg,
        "-accel",
        accel,
    ]

    if classic_cpu:
        args += ["-cpu", vm.cpu]
        warnings.append(
            f"CPU clásica «{vm.cpu}»: se usa TCG (emulación por software, "
            "más lenta) aunque KVM esté disponible."
        )
    elif kvm:
        args += ["-cpu", "host"]
    else:
        args += ["-cpu", "max"]
        if kvm_host and arch != host_arch:
            warnings.append(
                f"La arquitectura {arch} no se puede acelerar con KVM en un "
                f"host {host_arch or 'desconocido'}: se usará TCG (emulación "
                "por software, más lenta)."
            )
        else:
            warnings.append(
                "KVM no disponible: se usará TCG (emulación por software, mucho más lenta)."
            )

    # Firmware de las máquinas virt.
    if arch == "aarch64":
        firmware = find_aarch64_firmware(data_dir=resolved_data)
        if firmware is not None:
            if not firmware.is_file():
                raise QemuConfigError(
                    f"El firmware aarch64 no existe: {firmware} "
                    "(revisa VIBECBOX_AARCH64_FIRMWARE)."
                )
            args += ["-bios", str(firmware)]
        elif not _has_firmware_descriptor(resolved_data, AARCH64_FIRMWARE_DESCRIPTOR):
            raise QemuConfigError(
                "No se encontró firmware UEFI para aarch64. Instala edk2-aarch64 "
                "(edk2-aarch64-code.fd) o qemu-efi-aarch64, o define "
                "VIBECBOX_AARCH64_FIRMWARE."
            )
    elif arch == "riscv64" and managed:
        # OpenSBI lo carga QEMU desde su directorio de datos; un binario
        # gestionado sin datos de runtime puede quedarse sin firmware.
        if resolved_data is None or not (
            Path(resolved_data) / RISCV64_OPENSBI_NAME
        ).is_file():
            warnings.append(
                "Falta OpenSBI (opensbi-riscv64-generic-fw_dynamic.bin) en los "
                "datos de QEMU; el invitado riscv64 puede no arrancar."
            )

    args += ["-smp", str(vm.vcpus), "-m", f"{vm.ram_mb}M"]

    # Disco principal: VirtIO (moderno), IDE (SO clásicos), SCSI o NVMe.
    disk = vm.resolved_disk_path()
    if check_disk and not disk.is_file():
        warnings.append(
            f"El disco {disk} no existe todavía; créalo con create_disk()."
        )
    args += [
        "-drive",
        f"file={_escape(disk)},if=none,id=disk0,format=qcow2,cache=writeback,discard=unmap",
    ]
    scsi_controller = ["-device", "virtio-scsi-pci,id=scsi0"]
    if vm.disk_bus == "ide":
        args += ["-device", "ide-hd,drive=disk0,bus=ide.0"]
    elif vm.disk_bus == "scsi":
        args += scsi_controller + [
            "-device",
            "scsi-hd,drive=disk0,bus=scsi0.0",
        ]
    elif vm.disk_bus == "nvme":
        args += [
            "-device",
            f"nvme,drive=disk0,serial=vb{vm.id[:8]}",
        ]
    else:
        args += ["-device", "virtio-blk-pci,drive=disk0"]

    # ISO: CD IDE en SO clásicos y CD SCSI en el resto (NVMe no tiene CD).
    if vm.iso_path:
        iso = Path(vm.iso_path).expanduser()
        if check_disk and not iso.is_file():
            warnings.append(f"La ISO {iso} no existe.")
        args += [
            "-drive",
            f"file={_escape(iso)},if=none,id=cd0,media=cdrom,readonly=on,format=raw",
        ]
        if vm.disk_bus == "ide":
            args += ["-device", "ide-cd,drive=cd0,bus=ide.1"]
        elif vm.disk_bus == "scsi":
            args += [
                "-device",
                "scsi-cd,drive=cd0,bus=scsi0.0,lun=1",
            ]
        else:
            args += scsi_controller + [
                "-device",
                "scsi-cd,drive=cd0,bus=scsi0.0",
            ]

    # Disquete de 1,44 MB: controlador ISA estándar de PC (pc y q35).
    if vm.floppy_path:
        floppy = Path(vm.floppy_path).expanduser()
        if check_disk and not floppy.is_file():
            warnings.append(f"La imagen de disquete {floppy} no existe.")
        args += [
            "-drive",
            f"file={_escape(floppy)},if=floppy,index=0,format=raw",
        ]

    if vm.rtc_localtime:
        args += ["-rtc", "base=localtime"]

    args += ["-boot", f"order={BOOT_CODES[vm.boot_order]},menu=on"]

    # Red.
    nic_device = NIC_DEVICES[vm.nic]
    if vm.network == "user":
        netdev = "user,id=net0"
        if vm.ssh_port:
            netdev += f",hostfwd=tcp:127.0.0.1:{vm.ssh_port}-:22"
        args += ["-netdev", netdev, "-device", f"{nic_device},netdev=net0"]
    elif vm.network == "bridge":
        bridge_name = vm.bridge_name or NETWORK_BRIDGE
        args += [
            "-netdev",
            f"bridge,id=net0,br={_escape(bridge_name)}",
            "-device",
            f"{nic_device},netdev=net0",
        ]
        warnings.append(
            f"Red puente sobre «{bridge_name}»: requiere qemu-bridge-helper "
            "con permisos y el puente ya creado en el host."
        )

    # Sonido: tarjeta del invitado y salida del host.
    if vm.sound != "none":
        driver = audio_driver or vm.audio_driver or default_audio_driver()
        if driver not in AUDIO_DRIVERS:
            raise QemuConfigError(f"Salida de audio no soportada: {driver!r}")
        args += ["-audiodev", f"{driver},id=audio0"]
        if vm.sound == "hda":
            args += [
                "-device",
                "ich9-intel-hda",
                "-device",
                "hda-duplex,audiodev=audio0",
            ]
        else:
            device = SOUND_DEVICES_BY_ARCH.get(arch, SOUND_DEVICES).get(vm.sound)
            if device is None:
                raise QemuConfigError(
                    f"Sonido no soportado para {arch}: {vm.sound!r}"
                )
            args += ["-device", f"{device},audiodev=audio0"]
        if driver == "none":
            warnings.append(
                "Tarjeta de sonido sin salida al host (audio driver «none»): "
                "el invitado la detecta, pero no se oye."
            )

    args += ["-device", video_devices[vm.video]]

    # Entropía y ratón absoluto: mejoras de UX sin privilegios.
    args += [
        "-object",
        "rng-random,filename=/dev/urandom,id=rng0",
        "-device",
        "virtio-rng-pci,rng=rng0",
    ]
    if usb_tablet and vm.usb_tablet:
        args += ["-device", "qemu-xhci", "-device", "usb-tablet"]

    # Monitor desactivado (no hay consola interactiva) y QMP opcional para
    # solicitar un apagado ordenado del invitado.
    args += ["-monitor", "none"]
    if qmp_socket is not None:
        args += [
            "-qmp",
            f"unix:{_escape(qmp_socket)},server=on,wait=off",
        ]

    if display:
        args += ["-display", display]

    # Datos de QEMU: solo se fuerza -L si el binario es gestionado o se indica.
    if resolved_data is not None and (data_dir is not None or managed):
        args += ["-L", str(resolved_data)]
    elif managed:
        warnings.append(
            "Faltan los datos de runtime de QEMU (BIOS/keymaps) junto al binario "
            "gestionado; descarga share/qemu o define VIBECBOX_QEMU_DATA."
        )

    return BuildPlan(
        program=program,
        args=tuple(args),
        accel=accel,
        warnings=tuple(warnings),
        data_dir=str(resolved_data) if resolved_data else None,
    )


def build_args(vm: models.VMConfig, **kwargs: object) -> list[str]:
    """Atajo compatible: devuelve solo los argumentos (sin el programa)."""
    return list(plan_launch(vm, **kwargs).args)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Discos qcow2
# --------------------------------------------------------------------------- #
def _resolve_qemu_img(qemu_img: str | None) -> str:
    return qemu_img or core.require_binary(core.QEMU_IMG)


def create_disk(
    vm: models.VMConfig,
    *,
    qemu_img: str | None = None,
    force: bool = False,
    timeout: float = DISK_TIMEOUT_S,
) -> Path:
    """Crea el disco qcow2 de la VM si no existe. Idempotente por defecto."""
    if vm.disk_gb <= 0:
        raise DiskError("El tamaño de disco debe ser mayor que cero.")

    tool = _resolve_qemu_img(qemu_img)
    destination = vm.resolved_disk_path()

    if destination.exists() and destination.stat().st_size > 0 and not force:
        LOG.debug("Disco ya existente, no se recrea: %s", destination)
        return destination

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DiskError(f"No se pudo crear {destination.parent}: {exc}") from exc

    created = destination.with_name(f".{destination.name}.part")
    created.unlink(missing_ok=True)

    command = [
        tool,
        "create",
        "-f",
        "qcow2",
        "-o",
        "preallocation=metadata",
        str(created),
        f"{vm.disk_gb}G",
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiskError(f"No se pudo ejecutar qemu-img: {exc}") from exc

    if completed.returncode != 0:
        created.unlink(missing_ok=True)
        detail = (completed.stderr or completed.stdout or "").strip()
        raise DiskError(f"qemu-img falló ({completed.returncode}): {detail}")

    try:
        with created.open("rb") as handle:
            if handle.read(4) != QCOW2_MAGIC:
                raise DiskError("qemu-img no generó un qcow2 válido.")
        os.replace(created, destination)
    except DiskError:
        created.unlink(missing_ok=True)
        raise
    except OSError as exc:
        created.unlink(missing_ok=True)
        raise DiskError(f"No se pudo instalar {destination}: {exc}") from exc

    LOG.info("Disco creado: %s (%s GB)", destination, vm.disk_gb)
    return destination


def disk_info(path: str | Path, *, qemu_img: str | None = None) -> dict[str, object]:
    """Metadatos del disco vía ``qemu-img info --output=json``."""
    tool = _resolve_qemu_img(qemu_img)
    target = Path(path).expanduser()
    if not target.is_file():
        raise DiskError(f"El disco no existe: {target}")

    try:
        completed = subprocess.run(
            [tool, "info", "--output=json", str(target)],
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiskError(f"No se pudo ejecutar qemu-img info: {exc}") from exc

    if completed.returncode != 0:
        raise DiskError(
            f"qemu-img info falló: {(completed.stderr or completed.stdout).strip()}"
        )
    try:
        payload = json.loads(completed.stdout)
    except (ValueError, TypeError) as exc:
        raise DiskError("qemu-img info devolvió JSON inválido.") from exc
    if not isinstance(payload, dict):
        raise DiskError("qemu-img info devolvió un tipo inesperado.")
    return payload


def ensure_disk(vm: models.VMConfig, **kwargs: object) -> Path:
    """Alias explícito para el flujo de arranque de la Etapa 4."""
    return create_disk(vm, **kwargs)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Importar discos desde particiones o dispositivos reales
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class BlockDevice:
    """Disco o partición visible en el host."""

    name: str
    path: str
    size_bytes: int
    is_partition: bool
    readable: bool
    model: str | None = None


def list_block_devices(
    *,
    sysfs: str | Path = Path("/sys/class/block"),
    dev_root: str | Path = "/dev",
) -> list[BlockDevice]:
    """Lista discos y particiones leyendo sysfs (sin privilegios)."""
    root = Path(sysfs)
    if not root.is_dir():
        return []

    devices: list[BlockDevice] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        name = entry.name
        if name.startswith(SKIPPED_BLOCK_PREFIXES):
            continue
        try:
            sectors = int((entry / "size").read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            continue
        if sectors <= 0:
            continue
        try:
            model = (
                (entry / "device" / "model")
                .read_text(encoding="utf-8", errors="replace")
                .strip()
                or None
            )
        except OSError:
            model = None
        path = Path(dev_root) / name
        devices.append(
            BlockDevice(
                name=name,
                path=str(path),
                size_bytes=sectors * BLOCK_SECTOR_BYTES,
                is_partition=(entry / "partition").is_file(),
                readable=os.access(path, os.R_OK),
                model=model,
            )
        )
    return devices


def import_disk_image(
    source: str | Path,
    destination: str | Path,
    *,
    qemu_img: str | None = None,
    force: bool = False,
    timeout: float | None = IMPORT_TIMEOUT_S,
) -> Path:
    """Convierte una partición o disco (raw) en un qcow2 atómico.

    No usa sudo: el usuario necesita permiso de lectura sobre el origen.
    Escribe en un ``.part`` junto al destino, valida el magic qcow2 y lo
    instala con ``os.replace``.
    """
    src = Path(source).expanduser()
    dest = Path(destination).expanduser()

    if not src.exists():
        raise DiskError(f"El origen no existe: {src}")
    try:
        is_block = src.is_block_device()
    except OSError:
        is_block = False
    if not is_block and not src.is_file():
        raise DiskError(
            f"El origen no es una partición ni un dispositivo de bloque: {src}"
        )
    if not os.access(src, os.R_OK):
        raise DiskError(
            f"Sin permiso de lectura sobre {src}. Añade tu usuario al grupo "
            "«disk» o concede una ACL de lectura; vibecBox no usa sudo."
        )
    if dest.is_dir():
        raise DiskError(f"El destino es un directorio: {dest}")
    if dest.exists() and not force:
        raise DiskError(
            f"El destino ya existe: {dest}. Usa force=True para reemplazarlo."
        )
    try:
        if src.resolve() == dest.resolve():
            raise DiskError("El origen y el destino no pueden ser el mismo fichero.")
    except OSError:
        pass

    tool = _resolve_qemu_img(qemu_img)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DiskError(f"No se pudo crear {dest.parent}: {exc}") from exc

    created = dest.with_name(f".{dest.name}.part")
    created.unlink(missing_ok=True)
    command = [
        tool,
        "convert",
        "-f",
        "raw",
        "-O",
        "qcow2",
        str(src),
        str(created),
    ]
    LOG.info("Convirtiendo %s en imagen qcow2: %s", src, dest)
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        created.unlink(missing_ok=True)
        raise DiskError(
            f"La conversión de {src} superó el tiempo límite ({timeout} s)."
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        created.unlink(missing_ok=True)
        raise DiskError(f"No se pudo ejecutar qemu-img: {exc}") from exc

    if completed.returncode != 0:
        created.unlink(missing_ok=True)
        detail = (completed.stderr or completed.stdout or "").strip()
        raise DiskError(f"qemu-img convert falló ({completed.returncode}): {detail}")

    try:
        with created.open("rb") as handle:
            if handle.read(4) != QCOW2_MAGIC:
                raise DiskError("qemu-img no generó un qcow2 válido.")
        os.replace(created, dest)
    except DiskError:
        created.unlink(missing_ok=True)
        raise
    except OSError as exc:
        created.unlink(missing_ok=True)
        raise DiskError(f"No se pudo instalar {dest}: {exc}") from exc

    LOG.info("Imagen creada: %s", dest)
    return dest


# --------------------------------------------------------------------------- #
# Instantáneas y clonado con qemu-img
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SnapshotInfo:
    """Instantánea interna guardada dentro de un disco qcow2."""

    name: str
    snapshot_id: str = ""
    date: str = ""
    vm_state_size: int = 0


def snapshot_name_errors(
    name: str, *, existing: Iterable[str] = ()
) -> list[str]:
    """Errores del nombre de una instantánea (lista vacía si es válido)."""
    cleaned = (name or "").strip()
    if not cleaned:
        return ["El nombre de la instantánea no puede estar vacío."]
    if not SNAPSHOT_NAME_RE.match(cleaned):
        return [
            "El nombre de la instantánea debe tener 1-64 caracteres "
            "(letras, números, '.', '_' o '-') y empezar por letra o número."
        ]
    if cleaned in {str(item) for item in existing}:
        return [f"Ya existe una instantánea llamada «{cleaned}»."]
    return []


def _run_img(
    tool: str, arguments: list[str], *, timeout: float, action: str
) -> str:
    try:
        completed = subprocess.run(
            [tool, *arguments],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DiskError(
            f"{action} superó el tiempo límite ({timeout} s)."
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiskError(f"No se pudo ejecutar qemu-img: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise DiskError(f"{action} falló ({completed.returncode}): {detail}")
    return completed.stdout


def list_snapshots(
    path: str | Path, *, qemu_img: str | None = None
) -> list[SnapshotInfo]:
    """Instantáneas internas del disco qcow2 (vacío si no tiene)."""
    info = disk_info(path, qemu_img=qemu_img)
    raw = info.get("snapshots")
    if not isinstance(raw, list):
        return []
    snapshots: list[SnapshotInfo] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not name:
            continue
        date = ""
        seconds = item.get("date-sec")
        if isinstance(seconds, (int, float)):
            date = datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S")
        state_size = item.get("vm-state-size")
        snapshots.append(
            SnapshotInfo(
                name=str(name),
                snapshot_id=str(item.get("id") or ""),
                date=date,
                vm_state_size=state_size if isinstance(state_size, int) else 0,
            )
        )
    return snapshots


def create_snapshot(
    path: str | Path,
    name: str,
    *,
    qemu_img: str | None = None,
    timeout: float = SNAPSHOT_TIMEOUT_S,
) -> SnapshotInfo:
    """Crea una instantánea interna (la VM debe estar apagada)."""
    target = Path(path).expanduser()
    if not target.is_file():
        raise DiskError(f"El disco no existe: {target}")
    tool = _resolve_qemu_img(qemu_img)
    existing = [snap.name for snap in list_snapshots(target, qemu_img=tool)]
    errors = snapshot_name_errors(name, existing=existing)
    if errors:
        raise DiskError("; ".join(errors))
    clean = name.strip()
    _run_img(
        tool,
        ["snapshot", "-c", clean, str(target)],
        timeout=timeout,
        action="qemu-img snapshot -c",
    )
    for snap in list_snapshots(target, qemu_img=tool):
        if snap.name == clean:
            return snap
    return SnapshotInfo(name=clean)


def _require_snapshot(
    target: Path, name: str, *, qemu_img: str | None
) -> None:
    clean = (name or "").strip()
    if not clean:
        raise DiskError("Indica el nombre de la instantánea.")
    if not target.is_file():
        raise DiskError(f"El disco no existe: {target}")
    existing = [snap.name for snap in list_snapshots(target, qemu_img=qemu_img)]
    if clean not in existing:
        raise DiskError(f"La instantánea «{clean}» no existe en {target}.")


def restore_snapshot(
    path: str | Path,
    name: str,
    *,
    qemu_img: str | None = None,
    timeout: float = SNAPSHOT_TIMEOUT_S,
) -> None:
    """Restaura una instantánea interna (descarta los cambios posteriores)."""
    target = Path(path).expanduser()
    tool = _resolve_qemu_img(qemu_img)
    _require_snapshot(target, name, qemu_img=tool)
    _run_img(
        tool,
        ["snapshot", "-a", name.strip(), str(target)],
        timeout=timeout,
        action="qemu-img snapshot -a",
    )


def delete_snapshot(
    path: str | Path,
    name: str,
    *,
    qemu_img: str | None = None,
    timeout: float = SNAPSHOT_TIMEOUT_S,
) -> None:
    """Borra una instantánea interna sin tocar el estado actual del disco."""
    target = Path(path).expanduser()
    tool = _resolve_qemu_img(qemu_img)
    _require_snapshot(target, name, qemu_img=tool)
    _run_img(
        tool,
        ["snapshot", "-d", name.strip(), str(target)],
        timeout=timeout,
        action="qemu-img snapshot -d",
    )


def convert_qcow2(
    source: str | Path,
    destination: str | Path,
    *,
    qemu_img: str | None = None,
    force: bool = False,
    timeout: float = SNAPSHOT_TIMEOUT_S,
) -> Path:
    """Copia un disco qcow2 a otro archivo de forma atómica."""
    src = Path(source).expanduser()
    dest = Path(destination).expanduser()
    if not src.is_file():
        raise DiskError(f"El origen no existe: {src}")
    if dest.is_dir():
        raise DiskError(f"El destino es un directorio: {dest}")
    try:
        same = src.resolve() == dest.resolve()
    except OSError:
        same = False
    if same:
        raise DiskError("El origen y el destino no pueden ser el mismo fichero.")
    if dest.exists() and not force:
        raise DiskError(
            f"El destino ya existe: {dest}. Usa force=True para reemplazarlo."
        )

    tool = _resolve_qemu_img(qemu_img)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DiskError(f"No se pudo crear {dest.parent}: {exc}") from exc

    created = dest.with_name(f".{dest.name}.part")
    created.unlink(missing_ok=True)
    try:
        _run_img(
            tool,
            ["convert", "-O", "qcow2", str(src), str(created)],
            timeout=timeout,
            action="qemu-img convert",
        )
        with created.open("rb") as handle:
            if handle.read(4) != QCOW2_MAGIC:
                raise DiskError("qemu-img no generó un qcow2 válido.")
        os.replace(created, dest)
    except DiskError:
        created.unlink(missing_ok=True)
        raise
    except OSError as exc:
        created.unlink(missing_ok=True)
        raise DiskError(f"No se pudo instalar {dest}: {exc}") from exc
    return dest


def backup_disk(
    disk: str | Path,
    destination: str | Path,
    *,
    qemu_img: str | None = None,
    force: bool = False,
    timeout: float = SNAPSHOT_TIMEOUT_S,
) -> Path:
    """Guarda una copia completa del disco en un archivo qcow2 aparte."""
    return convert_qcow2(
        disk,
        destination,
        qemu_img=qemu_img,
        force=force,
        timeout=timeout,
    )


def restore_disk_backup(
    backup: str | Path,
    disk: str | Path,
    *,
    qemu_img: str | None = None,
    timeout: float = SNAPSHOT_TIMEOUT_S,
) -> Path:
    """Restaura una copia externa sobre el disco de la VM (reemplaza)."""
    return convert_qcow2(
        backup,
        disk,
        qemu_img=qemu_img,
        force=True,
        timeout=timeout,
    )


def clone_vm(
    vm: models.VMConfig,
    new_name: str,
    *,
    store: models.VMStore,
    disk_path: str | Path | None = None,
    qemu_img: str | None = None,
    force: bool = False,
) -> models.VMConfig:
    """Clona una VM apagada: copia su disco y guarda una configuración nueva."""
    name = (new_name or "").strip()
    errors = models.name_errors(name, existing_names=store.names())
    if errors:
        raise models.VMValidationError(errors)
    source = vm.resolved_disk_path()
    if not source.is_file():
        raise DiskError(f"El disco de la VM no existe: {source}")

    new_id = uuid.uuid4().hex
    draft = vm.copy_with(
        id=new_id,
        name=name,
        state=models.VMState.STOPPED,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    destination = (
        Path(disk_path).expanduser()
        if disk_path
        else draft.default_disk_path()
    )
    config = draft.copy_with(disk_path=str(destination))
    convert_qcow2(
        source,
        destination,
        qemu_img=qemu_img,
        force=force,
    )
    try:
        store.save(config)
    except (OSError, ValueError):
        destination.unlink(missing_ok=True)
        raise
    LOG.info("VM clonada: %s → %s (%s)", vm.name, name, destination)
    return config


def delete_vm_files(vm: models.VMConfig) -> list[Path]:
    """Borra el disco qcow2 de una VM y sus copias externas por defecto."""
    removed: list[Path] = []
    disk = vm.resolved_disk_path()
    try:
        if disk.is_file():
            disk.unlink()
            removed.append(disk)
    except OSError as exc:
        raise DiskError(f"No se pudo borrar el disco {disk}: {exc}") from exc

    snapshots_dir = core.data_home() / "snapshots"
    if snapshots_dir.is_dir():
        for path in sorted(snapshots_dir.glob(f"{vm.slug}-*.qcow2")):
            try:
                path.unlink()
                removed.append(path)
            except OSError as exc:
                raise DiskError(
                    f"No se pudo borrar la copia {path}: {exc}"
                ) from exc
    return removed


__all__ = [
    "AARCH64_FIRMWARE_NAME",
    "SNAPSHOT_NAME_RE",
    "delete_vm_files",
    "SNAPSHOT_TIMEOUT_S",
    "SnapshotInfo",
    "backup_disk",
    "clone_vm",
    "convert_qcow2",
    "create_snapshot",
    "delete_snapshot",
    "list_snapshots",
    "restore_disk_backup",
    "restore_snapshot",
    "snapshot_name_errors",
    "BLOCK_SECTOR_BYTES",
    "BOOT_CODES",
    "BuildPlan",
    "DISK_TIMEOUT_S",
    "DiskError",
    "IMPORT_TIMEOUT_S",
    "AUDIO_DRIVERS",
    "MACHINE_BY_ARCH",
    "NIC_DEVICES",
    "QCOW2_MAGIC",
    "SOUND_DEVICES",
    "SOUND_DEVICES_BY_ARCH",
    "QemuConfigError",
    "SKIPPED_BLOCK_PREFIXES",
    "VIDEO_DEVICES",
    "VIDEO_DEVICES_BY_ARCH",
    "BlockDevice",
    "build_args",
    "create_disk",
    "default_audio_driver",
    "disk_info",
    "ensure_disk",
    "find_aarch64_firmware",
    "find_data_dir",
    "import_disk_image",
    "list_block_devices",
    "list_bridges",
    "plan_launch",
]
