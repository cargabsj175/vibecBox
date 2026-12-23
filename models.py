#!/usr/bin/env python3
"""Modelo de datos de vibecBox (Python puro, sin PyQt6).

Este módulo es parte del backend: define ``VMConfig``, su validación contra las
capacidades del host y la persistencia JSON en ``~/.local/share/vibecBox/vms``.
No importa frameworks de GUI ni imprime por stdout.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Final, Iterable, Mapping

import vibecBox_core as core

LOG = logging.getLogger(__name__)

MIN_RAM_MB: Final[int] = 16
MIN_DISK_GB: Final[int] = 1
MAX_DISK_GB: Final[int] = 4096
MAX_NAME_LENGTH: Final[int] = 64
# Imagen de disquete estándar de 1,44 MB (80 pistas, 18 sectores, 2 caras).
FLOPPY_SIZE_BYTES: Final[int] = 1474560

ARCHES: Final[tuple[str, ...]] = ("x86_64", "aarch64", "riscv64")
DEFAULT_ARCH: Final[str] = "x86_64"
NETWORK_MODES: Final[tuple[str, ...]] = ("user", "bridge", "none")
# Tipos de máquina por arquitectura: pc (i440FX) añade buses ISA clásicos
# para Sound Blaster 16 y sistemas operativos antiguos.
MACHINES_BY_ARCH: Final[Mapping[str, tuple[str, ...]]] = {
    "x86_64": ("q35", "pc"),
    "aarch64": ("virt",),
    "riscv64": ("virt",),
}
DEFAULT_MACHINE_BY_ARCH: Final[Mapping[str, str]] = {
    "x86_64": "q35",
    "aarch64": "virt",
    "riscv64": "virt",
}
SOUND_MODELS: Final[tuple[str, ...]] = ("none", "ac97", "es1370", "hda", "sb16")
# Cadena vacía = detección automática en el host.
AUDIO_DRIVERS: Final[tuple[str, ...]] = (
    "",
    "none",
    "alsa",
    "dbus",
    "jack",
    "oss",
    "pipewire",
    "sdl",
)
NIC_MODELS: Final[tuple[str, ...]] = (
    "virtio-net",
    "e1000",
    "rtl8139",
    "ne2k_pci",
)
# CPU clásicas: al elegir una se usa TCG (emulación por software) aunque KVM
# esté disponible, porque KVM no emula bien estas CPU.
CPU_MODELS: Final[tuple[str, ...]] = (
    "auto",
    "486",
    "pentium",
    "pentium2",
    "pentium3",
    "qemu32",
)
CLASSIC_CPUS: Final[tuple[str, ...]] = tuple(
    cpu for cpu in CPU_MODELS if cpu != "auto"
)
DISK_BUSES: Final[tuple[str, ...]] = ("virtio", "ide", "scsi", "nvme")
_BRIDGE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
# Modelos de vídeo que cada binario de QEMU puede crear: en aarch64 no hay
# virtio-vga ni VGA genérico en la máquina virt (comprobado con -device help).
# cirrus y vmware son tarjetas PCI clásicas y solo se ofrecen en x86_64.
VIDEO_MODELS_BY_ARCH: Final[Mapping[str, tuple[str, ...]]] = {
    "x86_64": ("virtio-vga", "virtio-gpu", "std", "cirrus", "vmware"),
    "aarch64": ("virtio-gpu",),
    "riscv64": ("virtio-vga", "virtio-gpu"),
}
DEFAULT_VIDEO_BY_ARCH: Final[Mapping[str, str]] = {
    "x86_64": "virtio-vga",
    "aarch64": "virtio-gpu",
    "riscv64": "virtio-vga",
}
VIDEO_MODELS: Final[tuple[str, ...]] = (
    "virtio-vga",
    "virtio-gpu",
    "std",
    "cirrus",
    "vmware",
)
BOOT_ORDERS: Final[tuple[str, ...]] = ("disk", "cdrom", "network", "floppy")

_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9._-]+")
_NAME_FORBIDDEN: Final[frozenset[str]] = frozenset({"/", "\\", "\0"})


class VMValidationError(ValueError):
    """La configuración de la VM no cumple las reglas del proyecto."""

    def __init__(self, errors: Iterable[str]) -> None:
        self.errors: tuple[str, ...] = tuple(errors)
        super().__init__("; ".join(self.errors))


class VMState(str, Enum):
    """Estados visibles de una VM. El lanzamiento real llega en la Etapa 4."""

    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"
    ERROR = "error"

    @property
    def label(self) -> str:
        return {
            VMState.STOPPED: "Apagada",
            VMState.RUNNING: "En ejecución",
            VMState.PAUSED: "Pausada",
            VMState.ERROR: "Error",
        }[self]


def slugify(name: str) -> str:
    """Nombre seguro para ficheros (sin rutas ni caracteres raros)."""
    slug = _SLUG_RE.sub("-", name.strip().lower()).strip("-._")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:48] or "vm"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _bool_value(value: object, default: bool) -> bool:
    """Convierte un valor JSON o texto (si/no) a booleano."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "yes", "y", "true", "on", "si", "sí"}:
            return True
        if lowered in {"0", "no", "n", "false", "off"}:
            return False
    return default


def default_video_for(arch: str) -> str:
    """Modelo de vídeo recomendado para ``arch``."""
    return DEFAULT_VIDEO_BY_ARCH.get(arch, DEFAULT_VIDEO_BY_ARCH[DEFAULT_ARCH])


def default_machine_for(arch: str) -> str:
    """Tipo de máquina recomendado para ``arch``."""
    return DEFAULT_MACHINE_BY_ARCH.get(
        arch, DEFAULT_MACHINE_BY_ARCH[DEFAULT_ARCH]
    )


def bridge_name_errors(name: str) -> list[str]:
    """Errores del nombre de puente de red (vacío = usar el del entorno)."""
    if not name:
        return []
    if not _BRIDGE_RE.match(name):
        return [
            "El nombre del puente debe tener 1-15 caracteres "
            "(letras, números, '.', '_' o '-')."
        ]
    return []


def name_errors(
    name: str, *, existing_names: Iterable[str] = ()
) -> list[str]:
    """Errores del nombre de una VM (lista vacía si es válido)."""
    cleaned = (name or "").strip()
    if not cleaned:
        return ["El nombre no puede estar vacío."]
    if len(cleaned) > MAX_NAME_LENGTH:
        return [f"El nombre no puede superar {MAX_NAME_LENGTH} caracteres."]
    if any(ch in cleaned for ch in _NAME_FORBIDDEN):
        return ["El nombre no puede contener '/', '\\' ni caracteres nulos."]
    if cleaned.lower() in {other.strip().lower() for other in existing_names}:
        return [f"Ya existe una VM llamada «{cleaned}»."]
    return []


def iso_path_errors(
    iso_path: str | None, *, check_paths: bool = False
) -> list[str]:
    """Errores de la ISO indicada (lista vacía si no hay ISO o es válida)."""
    if not iso_path:
        return []
    iso = Path(iso_path).expanduser()
    if not iso.exists():
        return [f"La ISO no existe: {iso}"]
    if not iso.is_file():
        return [f"La ISO no es un fichero: {iso}"]
    if check_paths and iso.suffix.lower() != ".iso":
        return ["El fichero de instalación debería tener extensión .iso."]
    return []


def floppy_path_errors(
    floppy_path: str | None, *, check_paths: bool = False
) -> list[str]:
    """Errores de la imagen de disquete (vacío = sin disquetera)."""
    if not floppy_path:
        return []
    floppy = Path(floppy_path).expanduser()
    if not floppy.exists():
        return [f"La imagen de disquete no existe: {floppy}"]
    if not floppy.is_file():
        return [f"La imagen de disquete no es un fichero: {floppy}"]
    errors: list[str] = []
    if check_paths and floppy.suffix.lower() != ".img":
        errors.append(
            "La imagen de disquete debe tener extensión .img."
        )
    try:
        size = floppy.stat().st_size
    except OSError as exc:
        errors.append(f"No se pudo leer la imagen de disquete: {exc}")
    else:
        if size != FLOPPY_SIZE_BYTES:
            errors.append(
                "La imagen de disquete debe medir 1,44 MB "
                f"({FLOPPY_SIZE_BYTES} bytes); mide {size} bytes."
            )
    return errors


@dataclass
class VMConfig:
    """Definición declarativa de una VM. No conoce QEMU ni Qt."""

    name: str
    ram_mb: int = 2048
    vcpus: int = 2
    disk_gb: int = 20
    disk_path: str = ""
    iso_path: str | None = None
    floppy_path: str | None = None
    arch: str = DEFAULT_ARCH
    network: str = "user"
    bridge_name: str = ""
    ssh_port: int = 0
    nic: str = "virtio-net"
    video: str = "virtio-vga"
    boot_order: str = "disk"
    machine: str = "auto"
    sound: str = "none"
    audio_driver: str = ""
    disk_bus: str = "virtio"
    cpu: str = "auto"
    acpi: bool = True
    usb_tablet: bool = True
    rtc_localtime: bool = False
    template: str = ""
    notes: str = ""
    state: VMState = VMState.STOPPED
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: str = field(default_factory=_now)

    # -- derivados --------------------------------------------------------- #
    @property
    def slug(self) -> str:
        return slugify(self.name)

    def default_disk_path(self, root: Path | None = None) -> Path:
        base = root if root is not None else core.data_home() / "disks"
        return base / f"{self.slug}-{self.id[:8]}.qcow2"

    def resolved_disk_path(self) -> Path:
        return Path(self.disk_path).expanduser() if self.disk_path else self.default_disk_path()

    def resolved_machine(self) -> str:
        """Máquina QEMU efectiva (``auto`` usa la recomendada de la arq.)."""
        if self.machine and self.machine != "auto":
            return self.machine
        return default_machine_for(self.arch)

    # -- validación -------------------------------------------------------- #
    def validate(
        self,
        *,
        ram_max_mb: int,
        cores_max: int,
        existing_names: Iterable[str] = (),
        check_paths: bool = False,
    ) -> list[str]:
        """Devuelve la lista de errores; vacía si la configuración es válida."""
        errors: list[str] = []
        errors.extend(name_errors(self.name, existing_names=existing_names))

        if not isinstance(self.ram_mb, int):
            errors.append("La RAM debe ser un número entero de MB.")
        elif self.ram_mb < MIN_RAM_MB:
            errors.append(f"La RAM mínima es {MIN_RAM_MB} MB.")
        elif self.ram_mb > ram_max_mb:
            errors.append(f"La RAM no puede superar los {ram_max_mb} MB del host.")

        if not isinstance(self.vcpus, int):
            errors.append("Las vCPUs deben ser un número entero.")
        elif not 1 <= self.vcpus <= cores_max:
            errors.append(f"Las vCPUs deben estar entre 1 y {cores_max}.")

        if not isinstance(self.disk_gb, int):
            errors.append("El tamaño de disco debe ser un entero en GB.")
        elif not MIN_DISK_GB <= self.disk_gb <= MAX_DISK_GB:
            errors.append(
                f"El disco debe estar entre {MIN_DISK_GB} y {MAX_DISK_GB} GB."
            )

        if self.arch not in ARCHES:
            errors.append(f"Arquitectura inválida: {self.arch!r}.")
        elif self.video not in VIDEO_MODELS_BY_ARCH[self.arch]:
            errors.append(
                f"Vídeo inválido para {self.arch}: {self.video!r}."
            )
        if self.machine != "auto" and self.machine not in MACHINES_BY_ARCH.get(
            self.arch, ()
        ):
            errors.append(
                f"Tipo de máquina inválido para {self.arch}: {self.machine!r}."
            )
        if self.sound not in SOUND_MODELS:
            errors.append(f"Sonido inválido: {self.sound!r}.")
        elif self.sound == "sb16" and (
            self.arch != "x86_64" or self.resolved_machine() != "pc"
        ):
            errors.append(
                "Sound Blaster 16 (ISA) solo funciona en x86_64 con la "
                "máquina «pc» (i440FX)."
            )
        if self.audio_driver not in AUDIO_DRIVERS:
            errors.append(
                f"Salida de audio inválida: {self.audio_driver!r}."
            )
        if self.nic not in NIC_MODELS:
            errors.append(f"Tarjeta de red inválida: {self.nic!r}.")
        if self.disk_bus not in DISK_BUSES:
            errors.append(f"Bus de disco inválido: {self.disk_bus!r}.")
        elif self.disk_bus == "ide" and self.arch != "x86_64":
            errors.append("El bus de disco IDE solo está disponible en x86_64.")
        if self.cpu not in CPU_MODELS:
            errors.append(f"CPU inválida: {self.cpu!r}.")
        elif self.cpu != "auto" and self.arch != "x86_64":
            errors.append(
                f"La CPU clásica {self.cpu!r} solo está disponible en x86_64."
            )
        if not isinstance(self.ssh_port, int) or not 0 <= self.ssh_port <= 65535:
            errors.append("El puerto SSH debe estar entre 0 y 65535.")
        elif self.ssh_port and self.network != "user":
            errors.append(
                "El reenvío SSH solo se aplica a la red NAT (modo usuario)."
            )
        if self.network not in NETWORK_MODES:
            errors.append(f"Red inválida: {self.network!r}.")
        elif self.network == "bridge":
            errors.extend(bridge_name_errors(self.bridge_name))
        if self.boot_order not in BOOT_ORDERS:
            errors.append(f"Orden de arranque inválido: {self.boot_order!r}.")

        if self.iso_path:
            errors.extend(
                iso_path_errors(self.iso_path, check_paths=check_paths)
            )
        if self.floppy_path:
            if self.arch != "x86_64":
                errors.append(
                    "La disquetera solo está disponible en x86_64."
                )
            errors.extend(
                floppy_path_errors(self.floppy_path, check_paths=check_paths)
            )

        if self.template:
            template_errors = self._template_limit_errors()
            errors.extend(template_errors)

        return errors

    def _template_limit_errors(self) -> list[str]:
        """Límites de RAM, disco y vCPU de la plantilla usada (si existe)."""
        try:
            import templates as templates_mod
        except ImportError:  # pragma: no cover - módulo siempre presente
            return []
        template = templates_mod.get_template(self.template)
        if template is None:
            return []
        errors: list[str] = []
        if template.ram_max_mb and self.ram_mb > template.ram_max_mb:
            errors.append(
                f"La plantilla «{template.name}» admite como máximo "
                f"{template.ram_max_mb} MB de RAM."
            )
        if template.disk_max_gb and self.disk_gb > template.disk_max_gb:
            errors.append(
                f"La plantilla «{template.name}» admite como máximo "
                f"{template.disk_max_gb} GB de disco."
            )
        if template.vcpus_max and self.vcpus > template.vcpus_max:
            errors.append(
                f"La plantilla «{template.name}» admite como máximo "
                f"{template.vcpus_max} vCPU."
            )
        if self.ram_mb < template.ram_min_mb:
            errors.append(
                f"La plantilla «{template.name}» necesita al menos "
                f"{template.ram_min_mb} MB de RAM."
            )
        if self.disk_gb < template.disk_min_gb:
            errors.append(
                f"La plantilla «{template.name}» necesita al menos "
                f"{template.disk_min_gb} GB de disco."
            )
        return errors

    def assert_valid(
        self,
        *,
        ram_max_mb: int,
        cores_max: int,
        existing_names: Iterable[str] = (),
        check_paths: bool = False,
    ) -> None:
        errors = self.validate(
            ram_max_mb=ram_max_mb,
            cores_max=cores_max,
            existing_names=existing_names,
            check_paths=check_paths,
        )
        if errors:
            raise VMValidationError(errors)

    # -- serialización ----------------------------------------------------- #
    def to_dict(self) -> dict[str, object]:
        return {
            "schema": 1,
            "id": self.id,
            "name": self.name,
            "ram_mb": self.ram_mb,
            "vcpus": self.vcpus,
            "disk_gb": self.disk_gb,
            "disk_path": self.disk_path,
            "iso_path": self.iso_path,
            "floppy_path": self.floppy_path,
            "arch": self.arch,
            "machine": self.machine,
            "network": self.network,
            "bridge_name": self.bridge_name,
            "ssh_port": self.ssh_port,
            "nic": self.nic,
            "video": self.video,
            "boot_order": self.boot_order,
            "sound": self.sound,
            "audio_driver": self.audio_driver,
            "disk_bus": self.disk_bus,
            "cpu": self.cpu,
            "acpi": self.acpi,
            "usb_tablet": self.usb_tablet,
            "rtc_localtime": self.rtc_localtime,
            "template": self.template,
            "notes": self.notes,
            "state": self.state.value,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "VMConfig":
        if not isinstance(data, dict):
            raise VMValidationError(["El fichero de VM no contiene un objeto JSON."])

        try:
            state = VMState(str(data.get("state", VMState.STOPPED.value)))
        except ValueError:
            state = VMState.STOPPED

        disk_path = str(data.get("disk_path") or "")
        iso_value = data.get("iso_path")
        iso_path = str(iso_value).strip() if iso_value else None
        floppy_value = data.get("floppy_path")
        floppy_path = str(floppy_value).strip() if floppy_value else None

        return cls(
            name=str(data.get("name") or ""),
            ram_mb=int(data.get("ram_mb", 2048)),
            vcpus=int(data.get("vcpus", 2)),
            disk_gb=int(data.get("disk_gb", 20)),
            disk_path=disk_path,
            iso_path=iso_path,
            floppy_path=floppy_path,
            arch=str(data.get("arch") or DEFAULT_ARCH),
            machine=str(data.get("machine") or "auto"),
            network=str(data.get("network", "user")),
            bridge_name=str(data.get("bridge_name") or ""),
            ssh_port=int(data.get("ssh_port") or 0),
            nic=str(data.get("nic") or "virtio-net"),
            video=str(data.get("video", "virtio-vga")),
            boot_order=str(data.get("boot_order", "disk")),
            sound=str(data.get("sound") or "none"),
            audio_driver=str(data.get("audio_driver") or ""),
            disk_bus=str(data.get("disk_bus") or "virtio"),
            cpu=str(data.get("cpu") or "auto"),
            acpi=_bool_value(data.get("acpi"), True),
            usb_tablet=_bool_value(data.get("usb_tablet"), True),
            rtc_localtime=_bool_value(data.get("rtc_localtime"), False),
            template=str(data.get("template") or ""),
            notes=str(data.get("notes") or ""),
            state=state,
            id=str(data.get("id") or uuid.uuid4().hex),
            created_at=str(data.get("created_at") or _now()),
        )

    def copy_with(self, **changes: object) -> "VMConfig":
        return replace(self, **changes)


class VMStore:
    """Persistencia de una VM por fichero JSON, con escritura atómica."""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root).expanduser() if root else core.data_home() / "vms"

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, vm: VMConfig) -> Path:
        return self.root / f"{vm.id}.json"

    # -- lectura ----------------------------------------------------------- #
    def list(self) -> list[VMConfig]:
        if not self.root.is_dir():
            return []
        vms: list[VMConfig] = []
        for entry in sorted(self.root.glob("*.json")):
            try:
                data = json.loads(entry.read_text(encoding="utf-8"))
                vms.append(VMConfig.from_dict(data))
            except (OSError, ValueError, TypeError) as exc:
                LOG.warning("VM ilegible %s: %s", entry, exc)
        vms.sort(key=lambda vm: (vm.created_at, vm.name.lower()))
        return vms

    def get(self, vm_id: str) -> VMConfig | None:
        path = self.root / f"{vm_id}.json"
        try:
            return VMConfig.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None

    # -- escritura --------------------------------------------------------- #
    def save(self, vm: VMConfig) -> Path:
        self.ensure()
        destination = self.path_for(vm)
        payload = json.dumps(vm.to_dict(), indent=2, ensure_ascii=False) + "\n"

        fd, temp_name = tempfile.mkstemp(prefix=".vm-", suffix=".json", dir=self.root)
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, destination)
        finally:
            temp_path.unlink(missing_ok=True)
        return destination

    def delete(self, vm_id: str) -> None:
        (self.root / f"{vm_id}.json").unlink(missing_ok=True)

    def names(self, *, exclude_id: str | None = None) -> list[str]:
        return [
            vm.name
            for vm in self.list()
            if exclude_id is None or vm.id != exclude_id
        ]


__all__ = [
    "ARCHES",
    "AUDIO_DRIVERS",
    "BOOT_ORDERS",
    "CLASSIC_CPUS",
    "CPU_MODELS",
    "DISK_BUSES",
    "DEFAULT_ARCH",
    "DEFAULT_MACHINE_BY_ARCH",
    "DEFAULT_VIDEO_BY_ARCH",
    "FLOPPY_SIZE_BYTES",
    "MACHINES_BY_ARCH",
    "MAX_DISK_GB",
    "MAX_NAME_LENGTH",
    "MIN_DISK_GB",
    "MIN_RAM_MB",
    "NETWORK_MODES",
    "NIC_MODELS",
    "SOUND_MODELS",
    "VIDEO_MODELS",
    "VIDEO_MODELS_BY_ARCH",
    "VMConfig",
    "VMState",
    "VMStore",
    "VMValidationError",
    "bridge_name_errors",
    "default_machine_for",
    "default_video_for",
    "floppy_path_errors",
    "iso_path_errors",
    "name_errors",
    "slugify",
]
