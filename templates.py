#!/usr/bin/env python3
"""Plantillas de VM en formato INI, fáciles de copiar y editar.

Cada plantilla es un fichero ``*.ini`` con tres secciones:

  * ``[plantilla]``  — ``id``, ``nombre`` y ``descripcion``.
  * ``[limites]``    — rangos máximos de RAM, disco y vCPU (opcionales).
  * ``[maquina]``    — valores iniciales de ``VMConfig``.

Las plantillas integradas viven en ``templates/`` junto al código. El usuario
puede poner las suyas en ``~/.local/share/vibecBox/templates/`` o cambiar la
carpeta con ``VIBECBOX_TEMPLATES``. Este módulo es backend puro (sin Qt).
"""

from __future__ import annotations

import configparser
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Mapping

import models
import vibecBox_core as core

LOG = logging.getLogger(__name__)

TEMPLATE_SUFFIX: Final[str] = ".ini"
BUILTIN_DIR: Final[Path] = Path(__file__).resolve().parent / "templates"
_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_KNOWN_SECTIONS: Final[frozenset[str]] = frozenset(
    {"plantilla", "limites", "maquina"}
)
_INT_KEYS: Final[frozenset[str]] = frozenset(
    {"ram_mb", "vcpus", "disk_gb", "ssh_port"}
)
# Alias en español para el tamaño de disco.
_KEY_ALIASES: Final[dict[str, str]] = {"disco_gb": "disk_gb"}
_BOOL_KEYS: Final[frozenset[str]] = frozenset(
    {"acpi", "usb_tablet", "rtc_localtime"}
)
# Rutas opcionales: un valor vacío equivale a no configurado.
_OPTIONAL_PATH_KEYS: Final[frozenset[str]] = frozenset({"floppy_path"})
_STR_KEYS: Final[frozenset[str]] = frozenset(
    {
        "arch",
        "machine",
        "cpu",
        "disk_bus",
        "sound",
        "audio_driver",
        "nic",
        "network",
        "bridge_name",
        "video",
        "boot_order",
        "notes",
    }
)
_TRUE_VALUES: Final[frozenset[str]] = frozenset(
    {"1", "yes", "y", "true", "on", "si", "sí"}
)
_FALSE_VALUES: Final[frozenset[str]] = frozenset(
    {"0", "no", "n", "false", "off"}
)


class TemplateError(core.VibecBoxError):
    """La plantilla no se puede leer o tiene valores inválidos."""


@dataclass(frozen=True)
class Template:
    """Plantilla ya validada, lista para rellenar una VM."""

    id: str
    name: str
    description: str = ""
    config: Mapping[str, object] = field(default_factory=dict)
    ram_min_mb: int = models.MIN_RAM_MB
    ram_max_mb: int = 0  # 0 = sin límite propio
    vcpus_max: int = 0
    disk_min_gb: int = models.MIN_DISK_GB
    disk_max_gb: int = 0
    path: str = ""

    def limits_text(self) -> str:
        ram_hi = str(self.ram_max_mb) if self.ram_max_mb else "sin límite"
        disk_hi = str(self.disk_max_gb) if self.disk_max_gb else "sin límite"
        parts = [
            f"RAM {self.ram_min_mb}–{ram_hi} MB",
            f"disco {self.disk_min_gb}–{disk_hi} GB",
        ]
        if self.vcpus_max:
            parts.append(f"vCPU máx. {self.vcpus_max}")
        return " · ".join(parts)

    def build_config(self, name: str | None = None) -> models.VMConfig:
        """Crea un ``VMConfig`` con los valores de la plantilla."""
        config = models.VMConfig(name=name or self.name, template=self.id)
        if self.config:
            config = config.copy_with(**dict(self.config))
        return config


def template_dirs() -> list[Path]:
    """Carpetas de plantillas: entorno, o integradas + carpeta del usuario."""
    env = os.environ.get("VIBECBOX_TEMPLATES", "").strip()
    if env:
        return [
            Path(part).expanduser()
            for part in env.split(os.pathsep)
            if part.strip()
        ]
    return [BUILTIN_DIR, core.data_home() / "templates"]


def _parse_bool(raw: str, path: Path, key: str) -> bool:
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise TemplateError(
        f"{path}: «{key}» debe ser sí/no (valor: {raw!r})."
    )


def _parse_int(
    parser: configparser.ConfigParser,
    section: str,
    key: str,
    default: int,
    path: Path,
) -> int:
    raw = parser.get(section, key, fallback="").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise TemplateError(
            f"{path}: «{key}» debe ser un número entero (valor: {raw!r})."
        ) from exc


def parse_template(path: str | Path) -> Template:
    """Lee y valida un fichero de plantilla; lanza ``TemplateError``."""
    template_path = Path(path).expanduser()
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with template_path.open(encoding="utf-8") as handle:
            parser.read_file(handle)
    except OSError as exc:
        raise TemplateError(
            f"No se pudo leer la plantilla {template_path}: {exc}"
        ) from exc
    except configparser.Error as exc:
        raise TemplateError(
            f"Plantilla mal formada {template_path}: {exc}"
        ) from exc

    unknown = [s for s in parser.sections() if s not in _KNOWN_SECTIONS]
    if unknown:
        raise TemplateError(
            f"{template_path}: sección desconocida: {', '.join(unknown)} "
            "(usa [plantilla], [limites] y [maquina])."
        )
    if not parser.has_section("plantilla"):
        raise TemplateError(
            f"{template_path}: falta la sección [plantilla]."
        )

    template_id = parser.get("plantilla", "id", fallback="").strip()
    name = parser.get("plantilla", "nombre", fallback="").strip()
    description = (
        parser.get("plantilla", "descripcion", fallback="").strip()
        or parser.get("plantilla", "description", fallback="").strip()
    )
    if not template_id or not name:
        raise TemplateError(
            f"{template_path}: [plantilla] necesita «id» y «nombre»."
        )
    if not _ID_RE.match(template_id):
        raise TemplateError(
            f"{template_path}: «id» inválido ({template_id!r}); usa minúsculas, "
            "números, '.', '_' o '-'."
        )

    limits = {
        "ram_min_mb": _parse_int(
            parser, "limites", "ram_min_mb", models.MIN_RAM_MB, template_path
        ),
        "ram_max_mb": _parse_int(
            parser, "limites", "ram_max_mb", 0, template_path
        ),
        "vcpus_max": _parse_int(
            parser, "limites", "vcpus_max", 0, template_path
        ),
        "disk_min_gb": _parse_int(
            parser, "limites", "disco_min_gb", models.MIN_DISK_GB, template_path
        ),
        "disk_max_gb": _parse_int(
            parser, "limites", "disco_max_gb", 0, template_path
        ),
    }
    if limits["ram_min_mb"] < models.MIN_RAM_MB:
        raise TemplateError(
            f"{template_path}: ram_min_mb no puede ser menor que "
            f"{models.MIN_RAM_MB}."
        )
    if limits["ram_max_mb"] and limits["ram_max_mb"] < limits["ram_min_mb"]:
        raise TemplateError(
            f"{template_path}: ram_max_mb debe ser >= ram_min_mb."
        )
    if limits["disk_min_gb"] < models.MIN_DISK_GB:
        raise TemplateError(
            f"{template_path}: disco_min_gb no puede ser menor que "
            f"{models.MIN_DISK_GB}."
        )
    if limits["disk_max_gb"] and limits["disk_max_gb"] < limits["disk_min_gb"]:
        raise TemplateError(
            f"{template_path}: disco_max_gb debe ser >= disco_min_gb."
        )
    if limits["vcpus_max"] < 0:
        raise TemplateError(f"{template_path}: vcpus_max no puede ser negativo.")

    config: dict[str, object] = {}
    if parser.has_section("maquina"):
        for key, raw in parser.items("maquina"):
            normalized = key.strip().lower()
            normalized = _KEY_ALIASES.get(normalized, normalized)
            if normalized in _INT_KEYS:
                config[normalized] = _parse_int(
                    parser, "maquina", key, 0, template_path
                )
            elif normalized in _BOOL_KEYS:
                config[normalized] = _parse_bool(raw, template_path, key)
            elif normalized in _OPTIONAL_PATH_KEYS:
                value = raw.strip()
                config[normalized] = value or None
            elif normalized in _STR_KEYS:
                config[normalized] = raw.strip()
            else:
                raise TemplateError(
                    f"{template_path}: clave desconocida en [maquina]: "
                    f"«{key}»."
                )

    return Template(
        id=template_id,
        name=name,
        description=description,
        config=config,
        ram_min_mb=limits["ram_min_mb"],
        ram_max_mb=limits["ram_max_mb"],
        vcpus_max=limits["vcpus_max"],
        disk_min_gb=limits["disk_min_gb"],
        disk_max_gb=limits["disk_max_gb"],
        path=str(template_path),
    )


def load_templates(root: str | Path | None = None) -> list[Template]:
    """Carga las plantillas válidas; ignora las rotas con un aviso."""
    directories = [Path(root).expanduser()] if root is not None else template_dirs()
    by_id: dict[str, Template] = {}
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob(f"*{TEMPLATE_SUFFIX}")):
            try:
                template = parse_template(path)
            except TemplateError as exc:
                LOG.warning("Plantilla ignorada: %s", exc)
                continue
            by_id[template.id] = template
    return [by_id[key] for key in sorted(by_id)]


def get_template(
    template_id: str, root: str | Path | None = None
) -> Template | None:
    """Busca una plantilla por id; ``None`` si no existe."""
    if not template_id:
        return None
    for template in load_templates(root):
        if template.id == template_id:
            return template
    return None


__all__ = [
    "BUILTIN_DIR",
    "TEMPLATE_SUFFIX",
    "Template",
    "TemplateError",
    "get_template",
    "load_templates",
    "parse_template",
    "template_dirs",
]
