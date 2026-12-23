#!/usr/bin/env python3
"""Refresca las cachés del menú y de iconos tras una instalación real."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def _run(command: list[str]) -> None:
    """Ejecuta una herramienta de caché si existe; nunca hace fallar la instalación."""
    tool = command[0]
    if shutil.which(tool) is None:
        print(f"post-install: {tool} no está instalado; se omite.", file=sys.stderr)
        return
    try:
        subprocess.run(command, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"post-install: {tool} falló: {exc}", file=sys.stderr)


def main() -> int:
    # Los empaquetados con DESTDIR deben actualizar las cachés el gestor de
    # paquetes, no el script de instalación.
    if os.environ.get("DESTDIR"):
        return 0

    prefix = sys.argv[1]
    datadir = sys.argv[2]
    base = Path(prefix) / datadir

    _run(["update-desktop-database", str(base / "applications")])
    _run(["gtk-update-icon-cache", "-f", "-t", str(base / "icons" / "hicolor")])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
