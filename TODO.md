# TODO — vibecBox

Ideas pendientes, de más útil a menos.

1. **Probar las plantillas con ISOs reales** (Mandriva 2006, Debian 4, Win 98).
   Es lo único que falta para saber si arrancan e instalan de verdad; ajustar
   CPU o vídeo si fallan.
2. **Más modelos de vídeo**: añadir `cirrus` y `vmware` (QEMU los soporta)
   para SO antiguos que fallan con VGA estándar.
3. **Disquetera**: soporte de imagen `.img` de 1.44 MB para DOS, Windows 3.x
   y drivers de instalación.
4. **Discos extra y CD adicional**: hoy hay un disco y una ISO por VM; añadir
   un segundo disco o un segundo CD ayuda con instalaciones de varios CD.
5. **Instantáneas y clonado**: guardar copias del estado con `qemu-img`
   (snapshot interno o archivo aparte) y clonar una VM.
6. **Más plantillas**: FreeDOS, OS/2 Warp, ReactOS, Haiku o BeOS; y la
   documentación interna (`Memory.md`, `Skills.md`) actualizada.
7. **Exportar e importar máquinas**: exportar una VM a un paquete (un `.tar`
   con `vm.ini`, el disco `qcow2` y los datos necesarios) e importarlo en
   otra instalación, con opción de nueva ruta y nuevo UUID.
8. **Permisos de dispositivos**: añadir una regla udev con
   `TAG+="uaccess"` para unidades de CD y medios extraíbles. La aplica
   `systemd-logind` al usuario de la sesión activa: no necesita ayudante con
   root, setuid ni polkit propio. Para archivos de imagen fuera de `$HOME` se
   mantiene la pista de `setfacl`. No se recomienda dar acceso general a
   discos fijos.
