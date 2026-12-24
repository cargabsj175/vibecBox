# vibecBox

<img alt="vibecBox logo" src="https://github.com/cargabsj175/vibecBox/blob/main/vibecBox.png" />


**vibecBox** (*vivecode Box is not VirtualBox*) es una GUI de escritorio para Linux que
imita la experiencia visual y el flujo de trabajo de VirtualBox, pero ejecuta
**QEMU/KVM nativo**. No es un frontend de libvirt, no es un cliente remoto y no
reemplaza a QEMU: lo orquesta con la mejor configuración posible para el host.

<img width="1918" height="1038" alt="vibecBox" src="https://github.com/user-attachments/assets/5a217c9c-26a6-467c-a9d7-df93edb0425b" />


## Filosofía

Los principios no negociables de vibecBox son:

| # | Principio | Implicación |
|---|-----------|-------------|
| 1 | **Familiaridad con VirtualBox** | Misma jerarquía mental: lista de VMs, detalles, botones Nueva/Configuración/Iniciar/Apagar/Forzar y panel de logs. |
| 2 | **Rendimiento VirtIO** | `-machine q35`, `-accel kvm`, `-cpu host`, discos `virtio-blk`/`virtio-scsi`, red `virtio-net`, vídeo `virtio-vga`/`virtio-gpu`. |
| 3 | **Cero libvirt** | Sin daemon, sin XML, sin `virsh`, sin `libvirt-python`. Los argumentos se construyen en Python puro. |
| 4 | **Cero VNC/SPICE embebido** | La ventana de la VM la crea QEMU con backend **GTK** o **SDL**. vibecBox nunca captura el framebuffer ni dibuja un cliente remoto dentro de Qt. |
| 5 | **Descubrimiento dinámico de binarios** | Nunca rutas fijas. `shutil.which()` primero; fallback `~/.local/share/vibecBox/bin/`; descarga explícita como último recurso. |
| 6 | **Backend puro** | `vibecBox_core.py` y `models.py` no importan PyQt6, no abren ventanas y no imprimen por stdout. |
| 7 | **Cero privilegios** | vibecBox corre como usuario normal. Nunca `sudo`, salvo indicar al usuario cómo habilitar `/dev/kvm`. |

## Características

- **Rendimiento bruto VirtIO/KVM nativo**: configuración optimizada para QEMU/KVM sin capas intermedias.
- **Multi-arquitectura**: invitados x86_64 (KVM/TCG), aarch64 y riscv64 (TCG).
- **Configuración con pestañas**: las VMs creadas se editan como en VirtualBox (General, Sistema, Almacenamiento, Audio, Red y Pantalla).
- **Audio y red configurables**: AC97, HDA, ES1370 y Sound Blaster 16; NAT con reenvío SSH, adaptador puente en la red del host y tarjetas virtio-net, e1000, rtl8139 o ne2k_pci.
- **SO clásicos y distros retro**: disco y CD IDE, buses SCSI y NVMe, disquetera de 1,44 MB (`.img`), CPU 486/Pentium con TCG, sin ACPI ni tablet USB, y **plantillas** para MS-DOS, Windows 3.x/9x y Linux de los 2000 (Mandriva, Red Hat 9, Debian 4, openSUSE 10.2, Knoppix 5).
- **Discos desde particiones reales**: crea una imagen qcow2 desde una partición o un disco del host, sin `sudo`.
- **Instantáneas y clonado**: crea, restaura y elimina instantáneas internas del qcow2, guarda copias completas en archivo aparte y clona una VM con su propio disco.
- **Sin libvirt**: totalmente autónomo, sin daemones de sistema.
- **Sin VNC/SPICE**: la ventana es nativa de QEMU/GTK-SDL, sin framebuffer embebido.
- **Descubrimiento de binarios**: `shutil.which()` + directorio gestionado por el usuario.
- **Testing coverage**: suite completa de tests unitarios y de humo (Core, GUI, QemuPlan, QProcess Runner).

## Instalación rápida

```bash
# 1. Clonar el repositorio
git clone https://github.com/cargabsj175/vibecBox.git
cd vibecBox

# 2. Crear entorno virtual con site-packages del sistema
python3 -m venv .venv --system-site-packages

# 3. Instalar dependencias
source .venv/bin/activate
pip install -r requirements.txt

# 4. Verificar el entorno (opcional)
python3 test_core.py           # descubre binarios y capacidades del host
QT_QPA_PLATFORM=offscreen .venv/bin/python test_gui.py  # modelo + GUI offscreen
python3 test_qemu.py           # argumentos VirtIO y discos qcow2 (sin lanzar VM)
QT_QPA_PLATFORM=offscreen .venv/bin/python test_runner.py  # QMP, SIGTERM/SIGKILL
```

## Instalación system-wide con Meson

La instalación en `/usr` se hace con Meson. Las dependencias de ejecución
(**Python 3 y PyQt6 >= 6.4**) deben estar disponibles en el sistema: no se crea
`.venv` ni se descarga nada durante `meson install`.

```bash
meson setup build --prefix=/usr
meson compile -C build
meson test -C build              # valida el fichero .desktop
sudo meson install -C build
```

Resultado:

| Ruta | Contenido |
|---|---|
| `/usr/bin/vibecbox` | lanzador generado; invoca el Python del sistema |
| `/usr/share/vibecBox/` | módulos Python y `requirements.txt` de referencia |
| `/usr/share/doc/vibecBox/` | `LICENSE` y `README.md` |
| `/usr/share/applications/vibecbox.desktop` | entrada del menú (`Icon=vibecbox`) |
| `/usr/share/icons/hicolor/<tamaño>/apps/vibecbox.png` | iconos 16, 32, 48, 64, 128 y 256 px |

Notas:

- `sudo` se usa **solo para instalar**. vibecBox sigue corriendo como usuario
  normal, sin privilegios (principio 7 de `Agents.md`).
- Los datos, VMs y logs siguen en `~/.local/share/vibecBox` (XDG), nunca en
  `/usr`.
- Para instalar sin root, cambia el prefijo:
  `meson setup build --prefix=~/.local` y luego `meson install -C build`
  (asegúrate de tener `~/.local/bin` en el `PATH`).
- Desinstalación: `sudo ninja -C build uninstall`.
- Con `DESTDIR` el script de post-instalación no refresca las cachés; debe
  hacerlo el gestor de paquetes.

Si cambias el icono fuente `vibecBox.png`, regenera los tamaños antes de
reinstalar:

```bash
for s in 16 32 48 64 128 256; do
  mkdir -p "icons/${s}x${s}/apps"
  inkscape vibecBox.png --export-type=png \
    --export-filename="icons/${s}x${s}/apps/vibecbox.png" \
    --export-width="$s" --export-height="$s"
done
```

## Multi-arquitectura

Cada VM elige su arquitectura en el asistente: **x86_64** (la del host, con
KVM si está disponible), **aarch64** y **riscv64**. Los invitados de otra
arquitectura se emulan con **TCG** (`-cpu max`), porque KVM solo acelera
invitados de la misma arquitectura que el host.

| Arquitectura | Binario | Máquina | Vídeo | Firmware |
|---|---|---|---|---|
| x86_64 | `qemu-system-x86_64` | `q35` | virtio-vga, virtio-gpu, VGA, cirrus, vmware | BIOS de QEMU |
| aarch64 | `qemu-system-aarch64` | `virt` | virtio-gpu-pci | UEFI EDK2 (`edk2-aarch64-code.fd`), rutas de distro o `VIBECBOX_AARCH64_FIRMWARE` |
| riscv64 | `qemu-system-riscv64` | `virt` | virtio-vga, virtio-gpu-pci | OpenSBI que QEMU carga por su cuenta |

Los binarios se buscan con `shutil.which()`; la barra de estado y el
diagnóstico indican si faltan. Para un invitado aarch64/riscv64 usa una ISO
`...-arm64.iso` / `...-riscv64.iso` (o una imagen preparada para QEMU).

## Configurar una VM con pestañas

El asistente se usa solo para crear la VM. Para cambiar una VM ya creada,
`Máquina → Configuración` (o doble clic) abre una ventana con pestañas:

| Pestaña | Ajustes |
|---|---|
| General | Nombre, ISO, disquete y notas |
| Sistema | RAM, vCPU, arquitectura, tipo de máquina (`auto`, `q35`, `pc`, `virt`) y arranque |
| Almacenamiento | Fichero de disco, tamaño y bus (`virtio`, `ide`, `scsi`, `nvme`) |
| Audio | Tarjeta de sonido y salida del host |
| Red | Modo, puente, puerto SSH y tarjeta de red |
| Pantalla | Modelo de vídeo válido para la arquitectura |

### Audio

| Tarjeta | Dispositivo QEMU | Notas |
|---|---|---|
| AC97 | `AC97` | Por defecto en PCs antiguas; funciona en todas las arqs. |
| Intel HD Audio | `ich9-intel-hda` + `hda-duplex` | Recomendada para invitados modernos. |
| ES1370 | `ES1370` | Alternativa PCI clásica. |
| Sound Blaster 16 | `sb16` | ISA: requiere `x86_64` y máquina `pc`. |

La salida del host es automática (PipeWire si hay socket, ALSA si existe
`/dev/snd`, si no `none` para que el invitado vea la tarjeta sin sonar). Se
puede fijar por VM o con `VIBECBOX_AUDIO_DRIVER` (`none`, `pipewire`, `alsa`,
`sdl`, `oss`, `jack`, `dbus`).

### Almacenamiento

| Bus | Dispositivo QEMU | Uso |
|---|---|---|
| VirtIO | `virtio-blk-pci` + CD `virtio-scsi` | Recomendado para SO modernos. |
| IDE | `ide-hd` / `ide-cd` (solo x86_64) | SO clásicos y Linux de los años 2000. |
| SCSI | `virtio-scsi-pci` + `scsi-hd` / `scsi-cd` | Invitados con drivers SCSI. |
| NVMe | `nvme` (serial `vb<id>`) | SO modernos; la ISO se añade en un controlador SCSI. |

El bus IDE necesita `x86_64` y la máquina `pc`. NVMe no tiene unidad de CD:
la ISO se conecta con `virtio-scsi`.

### Red

- **NAT (modo usuario)**: la VM sale a Internet. El campo «Puerto SSH en el
  host» añade `hostfwd=tcp:127.0.0.1:<puerto>-:22`; después: `ssh -p <puerto> usuario@127.0.0.1`.
- **Adaptador puente**: la VM toma una IP del **mismo rango que el host**.
  Elige el puente (se listan los de `/sys/class/net/*/bridge`) y necesitas
  `qemu-bridge-helper` instalado con permiso sobre ese puente. Sin privilegios
  no se puede crear el puente desde vibecBox.
- **Sin red**.
- Tarjeta de red: `virtio-net` (recomendada), `e1000`, `rtl8139` o
  `ne2k_pci` (las dos últimas para sistemas operativos antiguos).

### Disquetera

Puedes conectar una imagen de disquete `.img` de 1,44 MB (1 474 560 bytes) en
el asistente o en **Configuración → General → Imagen de disquete**. QEMU la
conecta como unidad A (`if=floppy`) y solo está disponible en `x86_64` (pc y
q35). En **Arranque** elige **Disquete** para iniciar desde la imagen; si no
hay disquete conectado, QEMU pasa al disco duro. Es útil para instalar DOS,
Windows 3.x o cargar controladores de disco. La imagen se valida al elegirla:
extensión `.img` y tamaño exacto de 1,44 MB.

### Sistemas operativos clásicos (Windows 3.x / 9x)

En la pestaña **Sistema** elige `machine = pc` (i440FX), una CPU clásica
(`486`, `pentium`, `pentium2`, `pentium3` o `qemu32`), desmarca **ACPI** y
**Tablet USB** y marca **Reloj en hora local**. Una CPU clásica usa siempre
TCG (emulación por software) aunque el host tenga KVM. En **Almacenamiento**
elige el bus **IDE**: el disco y el CD se añaden como `ide-hd`/`ide-cd`.
Después puedes usar **Sound Blaster 16** (`sb16`), vídeo **VGA estándar**
(`std`), **Cirrus** (`cirrus`) o **VMware SVGA** (`vmware`), y red `rtl8139`
o `ne2k_pci`. Cirrus y VMware son tarjetas clásicas para invitados que fallan
con la VGA estándar; solo están disponibles en x86_64.

### Plantillas

El asistente **Nueva máquina virtual** incluye un selector de plantilla con:

| Plantilla | RAM inicial | Límite RAM | Disco inicial | Límite disco | Vídeo |
|---|---|---|---|---|---|
| MS-DOS 6.22 | 32 MB | 256 MB | 1 GB | 2 GB | `cirrus` |
| Windows 3.x (3.1 / 3.11) | 32 MB | 256 MB | 1 GB | 2 GB | `cirrus` |
| Windows 95 | 128 MB | 512 MB | 2 GB | 2 GB | `cirrus` |
| Windows 98 | 256 MB | 512 MB | 4 GB | 8 GB | `cirrus` |
| Mandriva Linux 2006 | 512 MB | 2048 MB | 8 GB | 32 GB | `vmware` |
| Red Hat Linux 9 | 256 MB | 1024 MB | 6 GB | 20 GB | `vmware` |
| Debian 4.0 «Etch» | 256 MB | 1024 MB | 6 GB | 20 GB | `vmware` |
| openSUSE 10.2 | 512 MB | 2048 MB | 8 GB | 32 GB | `vmware` |
| Knoppix 5 (live CD) | 512 MB | 2048 MB | 4 GB | 8 GB | `vmware` |

Las plantillas Windows usan `cirrus` y las de Linux usan `vmware`. Si un
invitado no muestra la interfaz gráfica, cambia el vídeo en **Pantalla** a
`std` o al otro modelo clásico. Las plantillas de MS-DOS y Windows 3.x
arrancan primero del disquete y, si no hay, del disco duro (`boot_order =
floppy`); su campo `floppy_path` está vacío y se rellena en el asistente o en
la configuración con una imagen `.img` de 1,44 MB.

Las plantillas son ficheros `.ini` con comentarios. Para crear la tuya, copia
uno de `templates/` (por ejemplo `templates/windows-98.ini`), cámbialo y
guárdalo en `~/.local/share/vibecBox/templates/`; aparecerá en el asistente.
Puedes usar otra carpeta con `VIBECBOX_TEMPLATES=/ruta`. Cada plantilla tiene
`[plantilla]` (id, nombre y descripción), `[limites]` (RAM, disco y vCPU) y
`[maquina]` (los valores de la VM). La guía completa está en
`templates/README.md`.

## Crear un disco desde una partición

`Archivo → Crear imagen desde partición…` lista los discos y particiones de
`/sys/class/block`, convierte el origen (raw) a qcow2 con
`qemu-img convert -f raw -O qcow2` y, si lo pides, crea una VM que usa esa
imagen como disco.

- No usa `sudo`: el usuario necesita permiso de lectura sobre el dispositivo
  (grupo `disk` o una ACL); si falta, el diálogo muestra el comando
  `sudo setfacl -m u:$USER:r /dev/sdX`, que ejecutas tú una vez. No se usa
  polkit porque haría falta un asistente con privilegios y vibecBox no eleva
  permisos.
- La conversión corre fuera del hilo de la interfaz y se escribe en un
  `.part` que se valida (magic qcow2) antes de reemplazar el destino.
- Una partición suelta no incluye la tabla de particiones: para arrancar
  suele hacer falta convertir el disco completo o un gestor de arranque
  propio.
- Equivalente por línea de comandos:
  `qemu-img convert -f raw -O qcow2 /dev/sdXn ~/.local/share/vibecBox/disks/particion.qcow2`.

## Instantáneas y clonado

`Máquina → Instantáneas…` abre la ventana de copias de la VM seleccionada.
Todas las operaciones se hacen con la VM apagada:

- **Instantáneas internas**: se guardan dentro del disco qcow2 con
  `qemu-img snapshot -c/-a/-d`. La lista muestra el nombre y la fecha; puedes
  crear una instantánea, restaurarla (descarta los cambios posteriores del
  disco) o eliminarla. El nombre admite letras, números, `.`, `_` y `-`
  (1-64 caracteres).
- **Copia completa en archivo aparte**: «Guardar copia…» ejecuta
  `qemu-img convert -O qcow2` y escribe un qcow2 independiente (por defecto
  en `~/.local/share/vibecBox/snapshots/<id>/`). «Restaurar copia…» reemplaza el
  disco actual de la VM con esa copia.
- **Clonar**: `Máquina → Clonar…` pide el nombre de la copia y la ruta del
  disco nuevo; copia el disco con `qemu-img convert` y guarda una VM nueva
  apagada con la misma configuración, otro identificador y su propio qcow2.

Las operaciones largas corren fuera del hilo de la interfaz y escriben en un
`.part` que se valida (magic qcow2) antes de reemplazar el destino. No se usa
`sudo`.

Al eliminar una VM (`Máquina → Eliminar` o el botón «Eliminar») se borran su
configuración JSON, su disco qcow2 y las copias externas guardadas en su
carpeta `~/.local/share/vibecBox/snapshots/<id>/`. La ventana de confirmación
muestra la ruta del disco antes de borrar. Si otra VM usa el mismo disco, el
disco se conserva. Las copias guardadas en otra ruta no se tocan.

La copia externa guarda el estado actual del disco, sin sus instantáneas
internas. Restaurar una copia reemplaza el disco completo y pierde las
instantáneas internas que tuviera.

## Acceso a CD y medios extraíbles (regla udev opcional)

Para usar un CD/DVD (`/dev/sr0`) o un disco USB como disco o ISO de una VM,
vibecBox necesita permiso de lectura sobre el dispositivo. El archivo
`udev/70-vibecbox-uaccess.rules` añade la etiqueta `uaccess` a unidades de CD y
medios extraíbles. La regla la aplica `systemd-logind`: da una ACL de lectura y
escritura al usuario de la sesión local activa y la retira al cerrar sesión. No
da acceso a discos fijos ni a otros usuarios.

La regla es opcional y se instala una sola vez con root. vibecBox nunca
instala reglas udev ni ejecuta `sudo`; la app sigue corriendo con los permisos
del usuario:

```bash
sudo install -Dm644 udev/70-vibecbox-uaccess.rules \
  /etc/udev/rules.d/70-vibecbox-uaccess.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=block
```

Después conecta de nuevo el medio o reinicia la sesión y comprueba la ACL con
`getfacl /dev/sr0` (o el dispositivo de tu USB). Si el archivo está fuera de
`$HOME` y no lo cubre la regla (por ejemplo, una ISO en otra partición), sigue
haciendo falta la pista de `sudo setfacl -m u:$USER:r <ruta>` que muestra el
diálogo de importar imagen.

## Correr los tests

La suite de tests se ejecuta desde el directorio raíz del proyecto:

```bash
# Tests que no requieren privilegios especiales
python3 test_core.py                    # valida descubrimiento de host y binarios
QT_QPA_PLATFORM=offscreen .venv/bin/python test_gui.py  # modelo + GUI offscreen
python3 test_qemu.py                    # argumentos QEMU y discos qcow2 (sin lanzar VM)
QT_QPA_PLATFORM=offscreen .venv/bin/python test_runner.py  # QProcess, QMP, ciclo de vida
```

**Notas importantes:**

- `test_core.py` requiere `/dev/kvm` disponible y operativo; si no está, marcará `WARN` pero no fallará críticamente.
- `test_runner.py` lanza QEMU con `-display none` (headless) y un disco sin SO invitado. No se abren ventanas.
- Todas las pruebas se ejecutan dentro de `.venv` para aislamiento completo.
- Si `/dev/kvm` no está accesible, sigue los pasos de `Agents.md` para agregar el usuario al grupo `kvm` y reiniciar la sesión.
