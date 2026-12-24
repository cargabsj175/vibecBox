# Plantillas de vibecBox

Las plantillas rellenan los valores de una máquina virtual nueva desde el
asistente «Nueva máquina virtual». Vienen plantillas para sistemas clásicos,
Linux de los años 2000, Windows moderno y distribuciones actuales:

Clásicos y retro:

- `dos.ini` — MS-DOS 6.22
- `windows-3x.ini` — Windows 3.1 / 3.11
- `windows-95.ini` — Windows 95
- `windows-98.ini` — Windows 98
- `mandriva-2006.ini` — Mandriva Linux 2006
- `redhat-9.ini` — Red Hat Linux 9
- `debian-4.ini` — Debian GNU/Linux 4.0 «Etch»
- `opensuse-10.ini` — openSUSE 10.2
- `knoppix-5.ini` — Knoppix 5 (live CD)
- `linux-2x.ini` — Linux kernel 2.x (genérico, retro)

Windows moderno:

- `windows-xp.ini` — Windows XP (2001)
- `windows-vista.ini` — Windows Vista (2006)
- `windows-7.ini` — Windows 7 (2009)
- `windows-8.ini` — Windows 8 / 8.1 (2012/2013)
- `windows-10.ini` — Windows 10 (2015)
- `windows-11.ini` — Windows 11 (2021)

Linux actual:

- `ubuntu.ini` — Ubuntu (moderno, LTS)
- `archlinux.ini` — Arch Linux (rolling release)

Los Linux de los años 2000 usan `machine = pc` y `disk_bus = ide` (sus
kernels no siempre conocen AHCI ni VirtIO), vídeo `vmware`, sonido `ac97` y
red `e1000`. Los sistemas DOS/Windows 3.x/95/98 usan vídeo `cirrus`.
Las plantillas `dos.ini` y `windows-3x.ini` incluyen `floppy_path` vacío y
`boot_order = floppy`: si conectas una imagen `.img` de 1,44 MB arrancan de
ella y, si no hay disquete, pasan al disco duro. Si un invitado no muestra la
interfaz gráfica, cambia `video` a `std` o al otro modelo clásico.
Los Linux usan la CPU automática con KVM; si el invitado no arranca, prueba
`cpu = pentium3` (usa TCG, más lento pero compatible).

## Crear tu propia plantilla

1. Copia uno de los ficheros `.ini` de esta carpeta.
2. Cámbialo con un editor de texto.
3. Guárdalo en `~/.local/share/vibecBox/templates/` con otro nombre `.ini`.
4. Abre vibecBox y elige la plantilla en el asistente.

También puedes usar otra carpeta con la variable de entorno
`VIBECBOX_TEMPLATES=/ruta/a/mis/plantillas`. Si ajustas la variable, vibecBox
lee solo esa carpeta (separada por `:` si hay varias).

## Qué significa cada apartado

`[plantilla]`:

| Clave | Significado |
|---|---|
| `id` | Nombre corto en minúsculas, sin espacios (se guarda en la VM). |
| `nombre` | Nombre que aparece en la lista del asistente. |
| `descripcion` | Texto de ayuda que se muestra al elegir la plantilla. |

`[limites]` (opcional):

| Clave | Significado |
|---|---|
| `ram_min_mb` / `ram_max_mb` | Mínimo y máximo de RAM en MB. |
| `vcpus_max` | Máximo de procesadores virtuales. |
| `disco_min_gb` / `disco_max_gb` | Mínimo y máximo de disco en GB. |

`[maquina]` (solo hace falta escribir lo que quieras cambiar):

| Clave | Valores |
|---|---|
| `ram_mb`, `vcpus`, `disco_gb` | Números enteros. |
| `arch` | `x86_64`, `aarch64` o `riscv64`. |
| `machine` | `auto`, `q35`, `pc` (para SO clásicos) o `virt`. |
| `cpu` | `auto`, `486`, `pentium`, `pentium2`, `pentium3` o `qemu32`. Una CPU clásica usa TCG (más lenta, pero compatible). |
| `disk_bus` | `virtio` (moderno), `ide` (SO clásicos), `scsi` (virtio-scsi) o `nvme` (SO modernos). El CD usa IDE con `ide` y SCSI con el resto. |
| `acpi` | `si` o `no`. |
| `usb_tablet` | `si` o `no` (el ratón USB necesita drivers en SO antiguos). |
| `rtc_localtime` | `si` pon el reloj en hora local (Windows lo espera); `no` usa UTC. |
| `sound` | `none`, `ac97`, `hda`, `es1370` o `sb16`. `sb16` exige `machine = pc` y `arch = x86_64`. |
| `audio_driver` | Vacío (automático), `none`, `pipewire`, `alsa`, `sdl`, `oss`, `jack` o `dbus`. |
| `nic` | `virtio-net`, `e1000`, `rtl8139` o `ne2k_pci`. |
| `network` | `user` (NAT), `bridge` (misma red que el host) o `none`. |
| `video` | `virtio-vga`, `virtio-gpu`, `std` (VGA estándar), `cirrus` (Cirrus VGA) o `vmware` (VMware SVGA). Cirrus y VMware solo valen en `x86_64`. |
| `boot_order` | `disk`, `cdrom`, `network` o `floppy` (disquete y, si no hay, disco). |
| `floppy_path` | Ruta opcional a una imagen `.img` de 1,44 MB (1 474 560 bytes); vacío = sin disquetera. Solo `x86_64`. |
| `notes` | Notas libres para la máquina. |

Si una plantilla tiene un error, vibecBox la ignora y escribe el motivo en el
log (`~/.local/share/vibecBox/vibecBox.log`).
