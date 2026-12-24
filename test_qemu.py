#!/usr/bin/env python3
"""Pruebas de la Etapa 3: argumentos QEMU y discos qcow2.

No lanza ninguna VM. Solo construye/inspecciona la línea de comandos y usa
``qemu-img`` para crear discos en un directorio temporal.

Uso:
    python3 test_qemu.py            # Python del sistema (sin PyQt6)
    python3 test_qemu.py --debug
"""

from __future__ import annotations

import argparse
import logging
import os
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

OK, WARN, FAIL = "OK", "WARN", "FAIL"
Row = tuple[str, str, str]


def has_pair(args: Sequence[str], flag: str, value: str) -> bool:
    return any(
        args[index] == flag and index + 1 < len(args) and args[index + 1] == value
        for index in range(len(args))
    )


def has_prefix(args: Sequence[str], flag: str, prefix: str) -> bool:
    return any(
        args[index] == flag
        and index + 1 < len(args)
        and args[index + 1].startswith(prefix)
        for index in range(len(args))
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tests de argumentos QEMU y qcow2.")
    parser.add_argument("--debug", action="store_true", help="logs DEBUG")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.ERROR,
        format="%(levelname)s %(name)s: %(message)s",
    )

    rows: list[Row] = []

    def check(status: str, label: str, detail: str = "") -> None:
        rows.append((status, label, detail))

    with tempfile.TemporaryDirectory(prefix="vibecbox-qemu-") as tmp:
        root = Path(tmp)
        os.environ["VIBECBOX_DATA_HOME"] = str(root / "data")

        import models
        import qemu
        import vibecBox_core as core

        data_dir = root / "share" / "qemu"
        data_dir.mkdir(parents=True)
        (data_dir / "bios-256k.bin").write_bytes(b"\x00" * 16)

        iso = root / "instalacion.iso"
        iso.write_bytes(b"\x00" * 2048)

        floppy = root / "disquete.img"
        floppy.write_bytes(b"\x00" * models.FLOPPY_SIZE_BYTES)

        disk = root / "discos" / "prueba.qcow2"
        disk.parent.mkdir(parents=True)
        disk.write_bytes(b"")  # existe pero vacío: create_disk lo recreará

        def vm(**overrides: object) -> models.VMConfig:
            base = models.VMConfig(
                name="Etapa 3",
                ram_mb=2048,
                vcpus=4,
                disk_gb=1,
                disk_path=str(disk),
                iso_path=str(iso),
                network="user",
                video="virtio-vga",
                boot_order="disk",
            )
            return base.copy_with(**overrides)

        qemu_path = core.require_binary(core.QEMU_SYSTEM)
        qemu_img = core.require_binary(core.QEMU_IMG)

        # ---------------------------------------------------------------- #
        # 1. Plan con KVM
        # ---------------------------------------------------------------- #
        plan = qemu.plan_launch(
            vm(),
            qemu_path=qemu_path,
            kvm_available=True,
            display="gtk",
            data_dir=data_dir,
        )
        a = plan.args
        kvm_checks = {
            "machine q35": has_pair(a, "-machine", "q35"),
            "accel kvm": has_pair(a, "-accel", "kvm"),
            "cpu host": has_pair(a, "-cpu", "host"),
            "smp 4": has_pair(a, "-smp", "4"),
            "ram 2048M": has_pair(a, "-m", "2048M"),
            "disco virtio": has_pair(a, "-device", "virtio-blk-pci,drive=disk0"),
            "red virtio": has_pair(a, "-device", "virtio-net-pci,netdev=net0"),
            "vídeo virtio": has_pair(a, "-device", "virtio-vga"),
            "boot c": has_pair(a, "-boot", "order=c,menu=on"),
            "display gtk": has_pair(a, "-display", "gtk"),
            "rng": has_pair(a, "-device", "virtio-rng-pci,rng=rng0"),
            "tablet": has_pair(a, "-device", "usb-tablet"),
            "-L": has_pair(a, "-L", str(data_dir)),
        }
        failed = [name for name, ok in kvm_checks.items() if not ok]
        check(
            OK if not failed else FAIL,
            "Plan KVM completo",
            "12/12 argumentos" if not failed else f"faltan: {', '.join(failed)}",
        )
        check(
            OK if plan.command()[0] == qemu_path and plan.accel == "kvm" else FAIL,
            "Programa y acelerador",
            f"{Path(plan.command()[0]).name} · {plan.accel}",
        )
        check(
            OK if plan.preview().startswith(qemu_path) and " -m 2048M " in plan.preview() else FAIL,
            "Vista previa",
            plan.preview()[:96] + "…",
        )
        check(
            OK if not plan.warnings else FAIL,
            "Sin avisos con KVM",
            f"{len(plan.warnings)} aviso(s)",
        )

        # ---------------------------------------------------------------- #
        # 2. Fallback TCG
        # ---------------------------------------------------------------- #
        tcg = qemu.plan_launch(vm(), qemu_path=qemu_path, kvm_available=False)
        check(
            OK
            if has_pair(tcg.args, "-accel", "tcg")
            and has_pair(tcg.args, "-cpu", "max")
            and not has_pair(tcg.args, "-cpu", "host")
            else FAIL,
            "Fallback TCG",
            "accel=tcg · cpu=max",
        )
        check(
            OK if any("TCG" in w for w in tcg.warnings) else FAIL,
            "Aviso TCG explícito",
            tcg.warnings[0] if tcg.warnings else "sin aviso",
        )

        # ---------------------------------------------------------------- #
        # 3. Orden de arranque, ISO, red y vídeo
        # ---------------------------------------------------------------- #
        boot_ok = True
        for order, code in qemu.BOOT_CODES.items():
            built = qemu.plan_launch(
                vm(boot_order=order), qemu_path=qemu_path, kvm_available=True
            )
            boot_ok &= has_pair(built.args, "-boot", f"order={code},menu=on")
        check(
            OK if boot_ok else FAIL,
            "Órdenes de arranque",
            "disk=c · cdrom=d · network=n · floppy=ac",
        )

        iso_plan = qemu.plan_launch(vm(), qemu_path=qemu_path, kvm_available=True)
        check(
            OK
            if has_prefix(iso_plan.args, "-drive", f"file={iso},")
            and has_pair(iso_plan.args, "-device", "scsi-cd,drive=cd0,bus=scsi0.0")
            and has_pair(iso_plan.args, "-device", "virtio-scsi-pci,id=scsi0")
            else FAIL,
            "ISO en CD SCSI",
            "scsi-cd sobre virtio-scsi",
        )

        check(
            OK if has_pair(iso_plan.args, "-monitor", "none") else FAIL,
            "Monitor desactivado",
            "-monitor none",
        )
        qmp_plan = qemu.plan_launch(
            vm(),
            qemu_path=qemu_path,
            kvm_available=True,
            qmp_socket=root / "run" / "prueba.qmp",
        )
        check(
            OK
            if has_prefix(qmp_plan.args, "-qmp", "unix:")
            and has_pair(qmp_plan.args, "-monitor", "none")
            else FAIL,
            "QMP opcional",
            "-qmp unix:…,server=on,wait=off",
        )

        no_iso = qemu.plan_launch(
            vm(iso_path=None), qemu_path=qemu_path, kvm_available=True
        )
        check(
            OK if not has_prefix(no_iso.args, "-device", "scsi-cd") else FAIL,
            "Sin ISO",
            "no añade CD",
        )

        floppy_plan = qemu.plan_launch(
            vm(floppy_path=str(floppy), boot_order="floppy"),
            qemu_path=qemu_path,
            kvm_available=True,
        )
        check(
            OK
            if has_pair(
                floppy_plan.args,
                "-drive",
                f"file={floppy},if=floppy,index=0,format=raw",
            )
            and has_pair(floppy_plan.args, "-boot", "order=ac,menu=on")
            else FAIL,
            "Disquete 1,44 MB",
            "if=floppy · boot order=ac",
        )
        missing_floppy = qemu.plan_launch(
            vm(floppy_path=str(root / "no-existe.img")),
            qemu_path=qemu_path,
            kvm_available=True,
        )
        check(
            OK
            if any("disquete" in warning for warning in missing_floppy.warnings)
            else FAIL,
            "Aviso disquete ausente",
            missing_floppy.warnings[0] if missing_floppy.warnings else "sin aviso",
        )
        no_floppy = qemu.plan_launch(
            vm(floppy_path=None), qemu_path=qemu_path, kvm_available=True
        )
        check(
            OK
            if not has_prefix(no_floppy.args, "-drive", "file=")
            or not any("if=floppy" in arg for arg in no_floppy.args)
            else FAIL,
            "Sin disquete",
            "no añade if=floppy",
        )
        bad_floppy = root / "mala.txt"
        bad_floppy.write_bytes(b"\x00" * 10)
        bad_floppy_errors = models.VMConfig(
            name="Disquete malo", floppy_path=str(bad_floppy)
        ).validate(ram_max_mb=4096, cores_max=8, check_paths=True)
        good_floppy_errors = models.VMConfig(
            name="Disquete bueno", floppy_path=str(floppy)
        ).validate(ram_max_mb=4096, cores_max=8, check_paths=True)
        check(
            OK
            if any("extensión" in error for error in bad_floppy_errors)
            and any("1,44" in error for error in bad_floppy_errors)
            and not good_floppy_errors
            and not models.floppy_path_errors(None)
            and models.floppy_path_errors("/no/existe.img")
            else FAIL,
            "Validación de disquete",
            "extensión .img y tamaño 1,44 MB",
        )
        floppy_arch_errors = models.VMConfig(
            name="Disquete aarch64", arch="aarch64", video="virtio-gpu",
            floppy_path=str(floppy),
        ).validate(ram_max_mb=4096, cores_max=8)
        floppy_arch_rejected = False
        for arch, binary in (
            ("aarch64", "/usr/bin/qemu-system-aarch64"),
            ("riscv64", "/usr/bin/qemu-system-riscv64"),
        ):
            try:
                qemu.plan_launch(
                    vm(arch=arch, video="virtio-gpu", floppy_path=str(floppy)),
                    qemu_path=binary,
                    kvm_available=True,
                    data_dir=data_dir,
                )
            except qemu.QemuConfigError:
                continue
            floppy_arch_rejected = True
        check(
            OK
            if any("x86_64" in error for error in floppy_arch_errors)
            and not floppy_arch_rejected
            else FAIL,
            "Disquete solo x86_64",
            "rechazado en aarch64/riscv64"
            if not floppy_arch_rejected
            else "disquete aceptado fuera de x86_64",
        )

        none_net = qemu.plan_launch(
            vm(network="none"), qemu_path=qemu_path, kvm_available=True
        )
        check(
            OK if not has_prefix(none_net.args, "-netdev", "user") else FAIL,
            "Red desactivada",
            "sin -netdev",
        )

        bridge = qemu.plan_launch(
            vm(network="bridge"), qemu_path=qemu_path, kvm_available=True
        )
        check(
            OK
            if has_prefix(bridge.args, "-netdev", "bridge,id=net0,br=")
            and any("puente" in w for w in bridge.warnings)
            else FAIL,
            "Red puente avisada",
            bridge.warnings[0] if bridge.warnings else "sin aviso",
        )

        # ---------------------------------------------------------------- #
        # 3.1 Sonido, máquina, NIC y red configurable
        # ---------------------------------------------------------------- #
        custom_bridge = qemu.plan_launch(
            vm(network="bridge", bridge_name="br1"),
            qemu_path=qemu_path,
            kvm_available=True,
        )
        check(
            OK
            if has_pair(custom_bridge.args, "-netdev", "bridge,id=net0,br=br1")
            and any("br1" in w for w in custom_bridge.warnings)
            else FAIL,
            "Puente personalizado",
            "br=br1",
        )

        ssh_plan = qemu.plan_launch(
            vm(network="user", ssh_port=2222),
            qemu_path=qemu_path,
            kvm_available=True,
        )
        check(
            OK
            if has_pair(
                ssh_plan.args,
                "-netdev",
                "user,id=net0,hostfwd=tcp:127.0.0.1:2222-:22",
            )
            else FAIL,
            "Reenvío SSH desde el host",
            "hostfwd 127.0.0.1:2222→22",
        )

        nic_plan = qemu.plan_launch(
            vm(network="user", nic="rtl8139"),
            qemu_path=qemu_path,
            kvm_available=True,
        )
        check(
            OK
            if has_pair(nic_plan.args, "-device", "rtl8139,netdev=net0")
            else FAIL,
            "Tarjeta de red rtl8139",
            "device rtl8139,netdev=net0",
        )

        ac97_plan = qemu.plan_launch(
            vm(sound="ac97"),
            qemu_path=qemu_path,
            kvm_available=True,
            audio_driver="none",
        )
        check(
            OK
            if has_pair(ac97_plan.args, "-audiodev", "none,id=audio0")
            and has_pair(ac97_plan.args, "-device", "AC97,audiodev=audio0")
            and any("sonido" in w for w in ac97_plan.warnings)
            else FAIL,
            "Sonido AC97",
            "-audiodev none · AC97",
        )

        hda_plan = qemu.plan_launch(
            vm(sound="hda"),
            qemu_path=qemu_path,
            kvm_available=True,
            audio_driver="none",
        )
        check(
            OK
            if has_pair(hda_plan.args, "-device", "ich9-intel-hda")
            and has_pair(hda_plan.args, "-device", "hda-duplex,audiodev=audio0")
            else FAIL,
            "Sonido HDA",
            "ich9-intel-hda + hda-duplex",
        )

        legacy_plan = qemu.plan_launch(
            vm(machine="pc", sound="sb16"),
            qemu_path=qemu_path,
            kvm_available=True,
            audio_driver="none",
        )
        check(
            OK
            if has_pair(legacy_plan.args, "-machine", "pc")
            and has_pair(legacy_plan.args, "-device", "sb16,audiodev=audio0")
            else FAIL,
            "Sound Blaster 16 en máquina pc",
            "machine pc · sb16",
        )

        try:
            qemu.plan_launch(
                vm(sound="sb16"), qemu_path=qemu_path, kvm_available=True
            )
        except qemu.QemuConfigError as exc:
            check(OK, "SB16 rechaza q35", str(exc)[:60])
        else:
            check(FAIL, "SB16 rechaza q35", "sb16 aceptado en q35")

        try:
            qemu.plan_launch(
                vm(sound="ac97"),
                qemu_path=qemu_path,
                kvm_available=True,
                audio_driver="inventado",
            )
        except qemu.QemuConfigError as exc:
            check(OK, "Audio driver inválido rechazado", str(exc)[:60])
        else:
            check(FAIL, "Audio driver inválido rechazado", "no lanzó error")

        # SO clásicos: IDE, CPU clásica con TCG, sin ACPI ni tablet USB.
        legacy_full = qemu.plan_launch(
            vm(
                machine="pc",
                cpu="pentium",
                disk_bus="ide",
                acpi=False,
                usb_tablet=False,
                rtc_localtime=True,
                sound="sb16",
                nic="rtl8139",
                video="std",
                boot_order="cdrom",
            ),
            qemu_path=qemu_path,
            kvm_available=True,
            audio_driver="none",
        )
        lf = legacy_full.args
        legacy_checks = {
            "machine pc acpi=off": has_pair(lf, "-machine", "pc,acpi=off"),
            "accel tcg": has_pair(lf, "-accel", "tcg"),
            "cpu pentium": has_pair(lf, "-cpu", "pentium")
            and not has_pair(lf, "-cpu", "host"),
            "disco ide": has_pair(lf, "-device", "ide-hd,drive=disk0,bus=ide.0"),
            "cd ide": has_pair(lf, "-device", "ide-cd,drive=cd0,bus=ide.1"),
            "sin virtio-scsi": not has_pair(lf, "-device", "virtio-scsi-pci,id=scsi0"),
            "rtc local": has_pair(lf, "-rtc", "base=localtime"),
            "sin tablet": not has_pair(lf, "-device", "usb-tablet")
            and not has_pair(lf, "-device", "qemu-xhci"),
            "sb16": has_pair(lf, "-device", "sb16,audiodev=audio0"),
            "nic rtl8139": has_pair(lf, "-device", "rtl8139,netdev=net0"),
            "video VGA": has_pair(lf, "-device", "VGA"),
        }
        failed = [name for name, ok in legacy_checks.items() if not ok]
        check(
            OK if not failed else FAIL,
            "Plan SO clásico (Windows 9x)",
            "11/11 argumentos" if not failed else f"faltan: {', '.join(failed)}",
        )
        check(
            OK
            if legacy_full.accel == "tcg"
            and any("TCG" in w and "pentium" in w.lower() for w in legacy_full.warnings)
            else FAIL,
            "CPU clásica fuerza TCG",
            legacy_full.warnings[0] if legacy_full.warnings else "sin aviso",
        )
        try:
            qemu.plan_launch(
                vm(arch="aarch64", video="virtio-gpu", cpu="pentium"),
                qemu_path="/usr/bin/qemu-system-aarch64",
                kvm_available=True,
                data_dir=data_dir,
            )
        except qemu.QemuConfigError as exc:
            check(OK, "CPU clásica rechaza aarch64", str(exc)[:60])
        else:
            check(FAIL, "CPU clásica rechaza aarch64", "pentium aceptado")
        try:
            qemu.plan_launch(
                vm(arch="aarch64", video="virtio-gpu", disk_bus="ide"),
                qemu_path="/usr/bin/qemu-system-aarch64",
                kvm_available=True,
                data_dir=data_dir,
            )
        except qemu.QemuConfigError as exc:
            check(OK, "IDE rechaza aarch64", str(exc)[:60])
        else:
            check(FAIL, "IDE rechaza aarch64", "ide aceptado")

        scsi_plan = qemu.plan_launch(
            vm(disk_bus="scsi"),
            qemu_path=qemu_path,
            kvm_available=True,
            audio_driver="none",
        )
        sa = scsi_plan.args
        check(
            OK
            if has_pair(sa, "-device", "virtio-scsi-pci,id=scsi0")
            and has_pair(sa, "-device", "scsi-hd,drive=disk0,bus=scsi0.0")
            and has_pair(sa, "-device", "scsi-cd,drive=cd0,bus=scsi0.0,lun=1")
            else FAIL,
            "Disco y CD SCSI",
            "virtio-scsi + scsi-hd + scsi-cd",
        )
        nvme_plan = qemu.plan_launch(
            vm(disk_bus="nvme"),
            qemu_path=qemu_path,
            kvm_available=True,
            audio_driver="none",
        )
        na = nvme_plan.args
        check(
            OK
            if any(arg.startswith("nvme,drive=disk0,serial=vb") for arg in na)
            and has_pair(na, "-device", "scsi-cd,drive=cd0,bus=scsi0.0")
            else FAIL,
            "Disco NVMe con CD SCSI",
            "nvme + scsi-cd",
        )

        check(
            OK
            if has_pair(
                qemu.plan_launch(
                    vm(machine="pc", video="std", boot_order="cdrom"),
                    qemu_path=qemu_path,
                    kvm_available=True,
                ).args,
                "-machine",
                "pc",
            )
            else FAIL,
            "Máquina pc (i440FX)",
            "-machine pc",
        )

        check(
            OK
            if has_pair(
                qemu.plan_launch(vm(video="std"), qemu_path=qemu_path).args,
                "-device",
                "VGA",
            )
            else FAIL,
            "Vídeo VGA estándar",
            "device VGA",
        )

        cirrus_plan = qemu.plan_launch(
            vm(video="cirrus"), qemu_path=qemu_path, kvm_available=True
        )
        check(
            OK if has_pair(cirrus_plan.args, "-device", "cirrus-vga") else FAIL,
            "Vídeo Cirrus VGA",
            "device cirrus-vga",
        )
        vmware_plan = qemu.plan_launch(
            vm(video="vmware"), qemu_path=qemu_path, kvm_available=True
        )
        check(
            OK if has_pair(vmware_plan.args, "-device", "vmware-svga") else FAIL,
            "Vídeo VMware SVGA",
            "device vmware-svga",
        )
        classic_video_errors: list[str] = []
        for arch, binary in (
            ("aarch64", "/usr/bin/qemu-system-aarch64"),
            ("riscv64", "/usr/bin/qemu-system-riscv64"),
        ):
            for video in ("cirrus", "vmware"):
                try:
                    qemu.plan_launch(
                        vm(arch=arch, video=video),
                        qemu_path=binary,
                        kvm_available=True,
                        data_dir=data_dir,
                    )
                except qemu.QemuConfigError:
                    continue
                classic_video_errors.append(f"{video} aceptado en {arch}")
        check(
            OK if not classic_video_errors else FAIL,
            "Vídeo clásico solo x86_64",
            "cirrus y vmware rechazados fuera de x86_64"
            if not classic_video_errors
            else "; ".join(classic_video_errors),
        )

        # qxl no está compilado en este QEMU: debe rechazarse, no generar basura.
        try:
            qemu.plan_launch(vm(video="qxl"), qemu_path=qemu_path)
        except qemu.QemuConfigError as exc:
            check(OK, "Vídeo no soportado", str(exc))
        else:
            check(FAIL, "Vídeo no soportado", "qxl aceptado por error")

        # ---------------------------------------------------------------- #
        # 4. Datos de runtime y -L
        # ---------------------------------------------------------------- #
        distro_plan = qemu.plan_launch(
            vm(), qemu_path="/usr/bin/qemu-system-x86_64", kvm_available=True
        )
        check(
            OK if not has_pair(distro_plan.args, "-L", "/usr/share/qemu") else FAIL,
            "Datos de distro",
            "sin -L (QEMU usa su prefijo)",
        )

        managed = root / "data" / "bin" / "qemu-system-x86_64"
        managed.parent.mkdir(parents=True)
        managed.write_bytes(b"\x00")
        managed.chmod(0o755)
        managed_plan = qemu.plan_launch(
            vm(),
            qemu_path=str(managed),
            kvm_available=True,
            data_dir=data_dir,
        )
        check(
            OK if has_pair(managed_plan.args, "-L", str(data_dir)) else FAIL,
            "Datos gestionados",
            f"-L {data_dir}",
        )

        # ---------------------------------------------------------------- #
        # 4.1 Multi-arquitectura (aarch64 y riscv64)
        # ---------------------------------------------------------------- #
        aarch64_fw = data_dir / qemu.AARCH64_FIRMWARE_NAME
        aarch64_fw.write_bytes(b"\x00" * 16)
        aarch64_plan = qemu.plan_launch(
            vm(arch="aarch64", video="virtio-gpu"),
            qemu_path="/usr/bin/qemu-system-aarch64",
            kvm_available=True,
            data_dir=data_dir,
        )
        aa = aarch64_plan.args
        aarch64_checks = {
            "machine virt": has_pair(aa, "-machine", "virt"),
            "accel tcg": has_pair(aa, "-accel", "tcg"),
            "cpu max": has_pair(aa, "-cpu", "max"),
            "firmware": has_pair(aa, "-bios", str(aarch64_fw)),
            "disco virtio": has_pair(aa, "-device", "virtio-blk-pci,drive=disk0"),
            "vídeo virtio-gpu-pci": has_pair(aa, "-device", "virtio-gpu-pci"),
        }
        failed = [name for name, ok in aarch64_checks.items() if not ok]
        check(
            OK if not failed else FAIL,
            "Plan aarch64 (TCG)",
            "6/6 argumentos" if not failed else f"faltan: {', '.join(failed)}",
        )
        check(
            OK
            if aarch64_plan.accel == "tcg"
            and any("aarch64" in w and "KVM" in w for w in aarch64_plan.warnings)
            else FAIL,
            "Aviso aarch64 sin KVM",
            aarch64_plan.warnings[0] if aarch64_plan.warnings else "sin aviso",
        )
        riscv_plan = qemu.plan_launch(
            vm(arch="riscv64", video="virtio-vga"),
            qemu_path="/usr/bin/qemu-system-riscv64",
            kvm_available=True,
        )
        ra = riscv_plan.args
        check(
            OK
            if has_pair(ra, "-machine", "virt")
            and has_pair(ra, "-accel", "tcg")
            and has_pair(ra, "-cpu", "max")
            and has_pair(ra, "-device", "virtio-vga")
            else FAIL,
            "Plan riscv64 (TCG)",
            "machine virt · virtio-vga · OpenSBI automático",
        )
        try:
            qemu.plan_launch(
                vm(arch="aarch64", video="virtio-vga"),
                qemu_path="/usr/bin/qemu-system-aarch64",
                kvm_available=True,
                data_dir=data_dir,
            )
        except qemu.QemuConfigError as exc:
            check(OK, "Vídeo inválido en aarch64", str(exc))
        else:
            check(FAIL, "Vídeo inválido en aarch64", "virtio-vga aceptado")
        try:
            qemu.plan_launch(
                vm(arch="mips64", video="virtio-vga"),
                qemu_path=qemu_path,
                kvm_available=True,
            )
        except qemu.QemuConfigError as exc:
            check(OK, "Arquitectura no soportada", str(exc))
        else:
            check(FAIL, "Arquitectura no soportada", "mips64 aceptado")

        custom_fw = root / "mi-uefi.fd"
        custom_fw.write_bytes(b"\x00" * 16)
        os.environ["VIBECBOX_AARCH64_FIRMWARE"] = str(custom_fw)
        try:
            env_plan = qemu.plan_launch(
                vm(arch="aarch64", video="virtio-gpu"),
                qemu_path="/usr/bin/qemu-system-aarch64",
                kvm_available=True,
                data_dir=data_dir,
            )
        finally:
            os.environ.pop("VIBECBOX_AARCH64_FIRMWARE", None)
        check(
            OK if has_pair(env_plan.args, "-bios", str(custom_fw)) else FAIL,
            "Firmware por entorno",
            custom_fw.name,
        )

        os.environ["VIBECBOX_AARCH64_FIRMWARE"] = str(root / "no-existe.fd")
        try:
            qemu.plan_launch(
                vm(arch="aarch64", video="virtio-gpu"),
                qemu_path="/usr/bin/qemu-system-aarch64",
                kvm_available=True,
                data_dir=data_dir,
            )
        except qemu.QemuConfigError as exc:
            check(OK, "Firmware inexistente rechazado", str(exc)[:60])
        else:
            check(FAIL, "Firmware inexistente rechazado", "no lanzó QemuConfigError")
        finally:
            os.environ.pop("VIBECBOX_AARCH64_FIRMWARE", None)

        # ---------------------------------------------------------------- #
        # 5. Configuraciones inválidas
        # ---------------------------------------------------------------- #
        invalid_ok = 0
        for kwargs in (
            {"ram_mb": 0},
            {"vcpus": 0},
            {"disk_gb": 0},
            {"boot_order": "usb"},
        ):
            try:
                qemu.plan_launch(vm(**kwargs), qemu_path=qemu_path)
            except qemu.QemuConfigError:
                invalid_ok += 1
        check(
            OK if invalid_ok == 4 else FAIL,
            "Configuraciones inválidas",
            f"{invalid_ok}/4 rechazadas",
        )

        # ---------------------------------------------------------------- #
        # 6. Disco real con qemu-img
        # ---------------------------------------------------------------- #
        created = qemu.create_disk(vm(), qemu_img=qemu_img)
        magic = created.read_bytes()[:4]
        check(
            OK if created.is_file() and magic == qemu.QCOW2_MAGIC else FAIL,
            "Disco qcow2 creado",
            f"{created.name} · {created.stat().st_size} B",
        )

        info = qemu.disk_info(created, qemu_img=qemu_img)
        expected = 1 * 1024**3
        check(
            OK
            if info.get("format") == "qcow2" and info.get("virtual-size") == expected
            else FAIL,
            "qemu-img info",
            f"format={info.get('format')} · virtual-size={info.get('virtual-size')}",
        )

        again = qemu.create_disk(vm(), qemu_img=qemu_img)
        check(
            OK if again == created and again.is_file() else FAIL,
            "Creación idempotente",
            "mismo fichero, sin recrear",
        )

        forced = qemu.create_disk(vm(), qemu_img=qemu_img, force=True)
        check(
            OK if forced == created and forced.read_bytes()[:4] == qemu.QCOW2_MAGIC else FAIL,
            "Recreación forzada",
            "qcow2 válido tras force",
        )

        try:
            qemu.create_disk(
                vm(disk_path=str(root / "otro" / "sin-tool.qcow2")),
                qemu_img=str(root / "no-existe"),
            )
        except qemu.DiskError as exc:
            check(OK, "qemu-img ausente", str(exc)[:60])
        else:
            check(FAIL, "qemu-img ausente", "no lanzó DiskError")

        try:
            qemu.disk_info(root / "fantasma.qcow2", qemu_img=qemu_img)
        except qemu.DiskError as exc:
            check(OK, "Disco inexistente", str(exc)[:60])
        else:
            check(FAIL, "Disco inexistente", "no lanzó DiskError")

        # ---------------------------------------------------------------- #
        # 7. Importar imagen desde una partición (raw) o dispositivo
        # ---------------------------------------------------------------- #
        raw_source = root / "particion.raw"
        with raw_source.open("wb") as handle:
            handle.write(b"\x00" * 4096)
            handle.write(b"datos" * 1024)
            handle.truncate(16 * 1024 * 1024)
        imported = root / "importada.qcow2"
        result = qemu.import_disk_image(raw_source, imported, qemu_img=qemu_img)
        imported_info = qemu.disk_info(result, qemu_img=qemu_img)
        check(
            OK
            if result == imported
            and imported.read_bytes()[:4] == qemu.QCOW2_MAGIC
            and imported_info.get("virtual-size") == 16 * 1024 * 1024
            else FAIL,
            "Importar raw → qcow2",
            f"virtual-size={imported_info.get('virtual-size')}",
        )
        try:
            qemu.import_disk_image(raw_source, imported, qemu_img=qemu_img)
        except qemu.DiskError as exc:
            check(OK, "Importar no sobrescribe", str(exc)[:60])
        else:
            check(FAIL, "Importar no sobrescribe", "sobrescribió sin force")
        replaced = qemu.import_disk_image(
            raw_source, imported, qemu_img=qemu_img, force=True
        )
        check(
            OK if replaced == imported else FAIL,
            "Importar con force",
            "imagen reemplazada",
        )
        try:
            qemu.import_disk_image(raw_source, raw_source, qemu_img=qemu_img, force=True)
        except qemu.DiskError as exc:
            check(OK, "Importar rechaza origen=destino", str(exc)[:60])
        else:
            check(FAIL, "Importar rechaza origen=destino", "no lanzó DiskError")
        try:
            qemu.import_disk_image(root / "fantasma.raw", root / "y.qcow2", qemu_img=qemu_img)
        except qemu.DiskError as exc:
            check(OK, "Importar rechaza origen ausente", str(exc)[:60])
        else:
            check(FAIL, "Importar rechaza origen ausente", "no lanzó DiskError")
        if os.geteuid() != 0:
            blocked = root / "bloqueada.raw"
            blocked.write_bytes(b"\x00" * 512)
            blocked.chmod(0o000)
            try:
                qemu.import_disk_image(blocked, root / "z.qcow2", qemu_img=qemu_img)
            except qemu.DiskError as exc:
                check(OK, "Importar sin permiso", str(exc)[:60])
            else:
                check(FAIL, "Importar sin permiso", "no lanzó DiskError")

        fake_sysfs = root / "sysfs"

        def make_dev(
            name: str, sectors: int, *, partition: bool = False, model: str | None = None
        ) -> None:
            entry = fake_sysfs / name
            entry.mkdir(parents=True)
            (entry / "size").write_text(f"{sectors}\n", encoding="ascii")
            if partition:
                (entry / "partition").write_text("1\n", encoding="ascii")
            if model:
                (entry / "device").mkdir()
                (entry / "device" / "model").write_text(model + "\n", encoding="utf-8")

        make_dev("sda", 2 * 1024 * 1024, model="Disco de prueba")
        make_dev("sda1", 1024 * 1024, partition=True)
        make_dev("loop0", 100)
        make_dev("sdb", 0)
        fake_dev = root / "dev"
        fake_dev.mkdir()
        (fake_dev / "sda").write_bytes(b"")
        (fake_dev / "sda1").write_bytes(b"")
        devices = qemu.list_block_devices(sysfs=fake_sysfs, dev_root=fake_dev)
        names = [device.name for device in devices]
        sda1 = next((device for device in devices if device.name == "sda1"), None)
        sda = next((device for device in devices if device.name == "sda"), None)
        check(
            OK
            if names == ["sda", "sda1"]
            and sda is not None
            and sda.model == "Disco de prueba"
            and sda1 is not None
            and sda1.is_partition
            and sda1.readable
            and sda1.size_bytes == 1024 * 1024 * 512
            else FAIL,
            "Listar dispositivos de bloque",
            ", ".join(names) or "ninguno",
        )

        net_sysfs = root / "net"
        (net_sysfs / "br0" / "bridge").mkdir(parents=True)
        (net_sysfs / "enp1s0").mkdir()
        check(
            OK
            if qemu.list_bridges(net_sysfs) == ["br0"]
            else FAIL,
            "Listar puentes de red",
            ", ".join(qemu.list_bridges(net_sysfs)) or "ninguno",
        )

        # ---------------------------------------------------------------- #
        # 7.1 Instantáneas internas, copia externa y clonado
        # ---------------------------------------------------------------- #
        snap_vm = vm(disk_path=str(root / "snap" / "vm.qcow2"))
        snap_disk = qemu.create_disk(snap_vm, qemu_img=qemu_img)
        base = qemu.create_snapshot(snap_disk, "base", qemu_img=qemu_img)
        qemu.create_snapshot(snap_disk, "antes-cambios", qemu_img=qemu_img)
        listed = qemu.list_snapshots(snap_disk, qemu_img=qemu_img)
        check(
            OK
            if base.name == "base"
            and [item.name for item in listed] == ["base", "antes-cambios"]
            and all(item.snapshot_id for item in listed)
            and not qemu.snapshot_name_errors("valida_1")
            and qemu.snapshot_name_errors("")
            and qemu.snapshot_name_errors("con espacio")
            else FAIL,
            "Instantáneas internas",
            ", ".join(item.name for item in listed) or "ninguna",
        )
        dup_rejected = False
        try:
            qemu.create_snapshot(snap_disk, "base", qemu_img=qemu_img)
        except qemu.DiskError:
            dup_rejected = True
        bad_name_rejected = False
        try:
            qemu.create_snapshot(snap_disk, "mal nombre", qemu_img=qemu_img)
        except qemu.DiskError:
            bad_name_rejected = True
        check(
            OK if dup_rejected and bad_name_rejected else FAIL,
            "Validación de instantáneas",
            "duplicado y nombre inválido rechazados",
        )
        qemu.restore_snapshot(snap_disk, "base", qemu_img=qemu_img)
        qemu.delete_snapshot(snap_disk, "antes-cambios", qemu_img=qemu_img)
        after_restore = [
            item.name for item in qemu.list_snapshots(snap_disk, qemu_img=qemu_img)
        ]
        missing_rejected = False
        try:
            qemu.restore_snapshot(snap_disk, "no-existe", qemu_img=qemu_img)
        except qemu.DiskError:
            missing_rejected = True
        check(
            OK if after_restore == ["base"] and missing_rejected else FAIL,
            "Restaurar y borrar instantánea",
            ", ".join(after_restore) or "ninguna",
        )

        backup = qemu.convert_qcow2(
            snap_disk, root / "copias" / "copia.qcow2", qemu_img=qemu_img
        )
        backup_info = qemu.disk_info(backup, qemu_img=qemu_img)
        source_info = qemu.disk_info(snap_disk, qemu_img=qemu_img)
        check(
            OK
            if backup.is_file()
            and backup.read_bytes()[:4] == qemu.QCOW2_MAGIC
            and backup_info.get("virtual-size") == source_info.get("virtual-size")
            else FAIL,
            "Copia externa del disco",
            backup.name,
        )
        backup_rejected = False
        try:
            qemu.convert_qcow2(snap_disk, backup, qemu_img=qemu_img)
        except qemu.DiskError:
            backup_rejected = True
        forced_backup = qemu.convert_qcow2(
            snap_disk, backup, qemu_img=qemu_img, force=True
        )
        check(
            OK if backup_rejected and forced_backup == backup else FAIL,
            "Copia externa no sobrescribe",
            "force reemplaza",
        )
        restored = qemu.convert_qcow2(
            backup, snap_disk, qemu_img=qemu_img, force=True
        )
        check(
            OK
            if restored == snap_disk
            and snap_disk.read_bytes()[:4] == qemu.QCOW2_MAGIC
            else FAIL,
            "Restaurar copia externa",
            snap_disk.name,
        )
        same_rejected = False
        try:
            qemu.convert_qcow2(snap_disk, snap_disk, qemu_img=qemu_img, force=True)
        except qemu.DiskError:
            same_rejected = True
        missing_backup_rejected = False
        try:
            qemu.convert_qcow2(
                root / "no-existe.qcow2", root / "x.qcow2", qemu_img=qemu_img
            )
        except qemu.DiskError:
            missing_backup_rejected = True
        check(
            OK if same_rejected and missing_backup_rejected else FAIL,
            "Conversión rechaza origen inválido",
            "mismo fichero y origen ausente",
        )

        clone_store = models.VMStore(root / "clone-store")
        clone_store.save(snap_vm)
        clone_disk = root / "clones" / "clon.qcow2"
        clone = qemu.clone_vm(
            snap_vm,
            "VM clonada",
            store=clone_store,
            disk_path=clone_disk,
            qemu_img=qemu_img,
        )
        clone_info = qemu.disk_info(clone_disk, qemu_img=qemu_img)
        check(
            OK
            if clone.id != snap_vm.id
            and clone.name == "VM clonada"
            and clone.disk_path == str(clone_disk)
            and clone.state == models.VMState.STOPPED
            and clone_store.get(clone.id) is not None
            and clone_info.get("virtual-size") == source_info.get("virtual-size")
            else FAIL,
            "Clonar VM",
            f"{clone.name} · {clone.id[:8]}",
        )
        duplicate_name_rejected = False
        try:
            qemu.clone_vm(
                snap_vm,
                "VM clonada",
                store=clone_store,
                disk_path=root / "clones" / "otro.qcow2",
                qemu_img=qemu_img,
            )
        except models.VMValidationError:
            duplicate_name_rejected = True
        exists_rejected = False
        try:
            qemu.clone_vm(
                snap_vm,
                "Otra copia",
                store=clone_store,
                disk_path=clone_disk,
                qemu_img=qemu_img,
            )
        except qemu.DiskError:
            exists_rejected = True
        default_clone = qemu.clone_vm(
            snap_vm, "Copia por defecto", store=clone_store, qemu_img=qemu_img
        )
        missing_source_rejected = False
        try:
            qemu.clone_vm(
                models.VMConfig(
                    name="Sin disco",
                    disk_path=str(root / "no-existe.qcow2"),
                ),
                "Huérfana",
                store=clone_store,
                qemu_img=qemu_img,
            )
        except qemu.DiskError:
            missing_source_rejected = True
        check(
            OK
            if duplicate_name_rejected
            and exists_rejected
            and missing_source_rejected
            and Path(default_clone.disk_path).is_file()
            and default_clone.id != snap_vm.id
            else FAIL,
            "Validación de clonado",
            "nombre duplicado, destino existente y origen ausente rechazados",
        )

        delete_vm_cfg = models.VMConfig(
            name="VM para borrar",
            disk_gb=1,
            disk_path=str(root / "borrar" / "vm.qcow2"),
        )
        delete_disk = qemu.create_disk(delete_vm_cfg, qemu_img=qemu_img)
        snap_dir = core.data_home() / "snapshots" / delete_vm_cfg.id
        snap_dir.mkdir(parents=True, exist_ok=True)
        default_backup = snap_dir / f"{delete_vm_cfg.slug}-20260101-000000.qcow2"
        default_backup.write_bytes(b"copia")
        other_backup = core.data_home() / "snapshots" / "otra" / "copia.qcow2"
        other_backup.parent.mkdir(parents=True, exist_ok=True)
        other_backup.write_bytes(b"otra")
        removed_files = qemu.delete_vm_files(delete_vm_cfg)
        check(
            OK
            if not delete_disk.exists()
            and not default_backup.exists()
            and other_backup.exists()
            and sorted(removed_files) == sorted([delete_disk, default_backup])
            else FAIL,
            "Borrar archivos de la VM",
            f"{len(removed_files)} archivo(s) borrado(s)",
        )
        other_backup.unlink(missing_ok=True)
        missing_removed = qemu.delete_vm_files(delete_vm_cfg)
        check(
            OK if missing_removed == [] else FAIL,
            "Borrar VM sin archivos",
            "sin error si ya no existen",
        )
        shared_store = models.VMStore(root / "shared-store")
        shared_one = models.VMConfig(
            name="VM compartida 1",
            disk_gb=1,
            disk_path=str(root / "compartido" / "vm.qcow2"),
        )
        shared_two = shared_one.copy_with(
            id="vm-compartida-2", name="VM compartida 2"
        )
        shared_disk = qemu.create_disk(shared_one, qemu_img=qemu_img)
        shared_store.save(shared_one)
        shared_store.save(shared_two)
        shared_removed = qemu.delete_vm_files(shared_one, store=shared_store)
        check(
            OK
            if shared_disk.exists()
            and qemu.disk_is_shared(shared_one, shared_store)
            and shared_removed == []
            else FAIL,
            "Disco compartido entre VMs",
            "el disco se conserva al borrar una VM",
        )

        # ---------------------------------------------------------------- #
        # 8. Plantillas de SO clásicos
        # ---------------------------------------------------------------- #
        import templates as templates_mod

        builtin = templates_mod.load_templates()
        builtin_ids = [template.id for template in builtin]
        check(
            OK
            if {"dos", "windows-3x", "windows-95", "windows-98"}.issubset(
                set(builtin_ids)
            )
            else FAIL,
            "Plantillas integradas",
            ", ".join(builtin_ids) or "ninguna",
        )
        retro_ids = {
            "mandriva-2006",
            "redhat-9",
            "debian-4",
            "opensuse-10",
            "knoppix-5",
        }
        mandriva = templates_mod.get_template("mandriva-2006")
        mandriva_config = (
            mandriva.build_config("Mi Mandriva") if mandriva else None
        )
        check(
            OK
            if retro_ids.issubset(set(builtin_ids))
            and mandriva_config is not None
            and mandriva_config.machine == "pc"
            and mandriva_config.disk_bus == "ide"
            and mandriva_config.sound == "ac97"
            and mandriva_config.nic == "e1000"
            and mandriva_config.video == "vmware"
            and not mandriva_config.rtc_localtime
            else FAIL,
            "Plantillas retro Linux",
            ", ".join(sorted(retro_ids & set(builtin_ids))) or "ninguna",
        )
        dos = templates_mod.get_template("dos")
        dos_config = dos.build_config("Mi DOS") if dos else None
        win3x = templates_mod.get_template("windows-3x")
        win3x_config = win3x.build_config("Mi Windows 3.x") if win3x else None
        check(
            OK
            if dos_config is not None
            and win3x_config is not None
            and dos_config.machine == "pc"
            and dos_config.cpu == "486"
            and dos_config.disk_bus == "ide"
            and dos_config.video == "cirrus"
            and dos_config.boot_order == "floppy"
            and dos_config.floppy_path is None
            and win3x_config.boot_order == "floppy"
            and win3x_config.floppy_path is None
            and not dos_config.validate(ram_max_mb=4096, cores_max=8)
            and not win3x_config.validate(ram_max_mb=4096, cores_max=8)
            else FAIL,
            "Plantillas DOS y Windows 3.x",
            "DOS + Windows 3.x con arranque de disquete",
        )
        win95 = templates_mod.get_template("windows-95")
        win95_config = win95.build_config("Mi Windows 95") if win95 else None
        check(
            OK
            if win95_config is not None
            and win95_config.template == "windows-95"
            and win95_config.machine == "pc"
            and win95_config.cpu == "pentium"
            and win95_config.disk_bus == "ide"
            and win95_config.sound == "sb16"
            and win95_config.video == "cirrus"
            and not win95_config.acpi
            and not win95_config.usb_tablet
            and win95_config.rtc_localtime
            else FAIL,
            "Plantilla Windows 95",
            f"{win95_config.ram_mb} MB · {win95_config.disk_gb} GB"
            if win95_config
            else "no cargada",
        )
        expected_template_videos = {
            **{template_id: "vmware" for template_id in retro_ids},
            "windows-3x": "cirrus",
            "windows-95": "cirrus",
            "windows-98": "cirrus",
        }
        bad_videos: list[str] = []
        for template_id, expected in expected_template_videos.items():
            template = templates_mod.get_template(template_id)
            if template is None:
                bad_videos.append(f"{template_id}: falta")
                continue
            actual = template.build_config().video
            if actual != expected:
                bad_videos.append(f"{template_id}: {actual} != {expected}")
        check(
            OK if not bad_videos else FAIL,
            "Vídeo en plantillas",
            "Windows cirrus · Linux vmware"
            if not bad_videos
            else "; ".join(bad_videos),
        )
        win95_errors = (
            win95_config.validate(ram_max_mb=4096, cores_max=8)
            if win95_config
            else ["sin config"]
        )
        check(
            OK if win95_config is not None and not win95_errors else FAIL,
            "VM de plantilla válida",
            "sin errores" if not win95_errors else "; ".join(win95_errors),
        )
        over_config = (
            win95_config.copy_with(ram_mb=1024, disk_gb=4, vcpus=2)
            if win95_config
            else None
        )
        over_errors = (
            over_config.validate(ram_max_mb=4096, cores_max=8)
            if over_config
            else []
        )
        check(
            OK
            if any("512" in error for error in over_errors)
            and any("2 GB" in error for error in over_errors)
            and any("1 vCPU" in error for error in over_errors)
            else FAIL,
            "Límites de plantilla",
            f"{len(over_errors)} errores",
        )

        custom_dir = root / "plantillas-propias"
        custom_dir.mkdir()
        (custom_dir / "mi-sistema.ini").write_text(
            "[plantilla]\n"
            "id = mi-sistema\n"
            "nombre = Mi sistema\n"
            "descripcion = Plantilla de prueba\n"
            "[limites]\n"
            "ram_min_mb = 16\n"
            "ram_max_mb = 128\n"
            "disco_max_gb = 3\n"
            "[maquina]\n"
            "ram_mb = 64\n"
            "disco_gb = 2\n"
            "machine = pc\n"
            "cpu = 486\n"
            "disk_bus = ide\n"
            "acpi = no\n"
            "usb_tablet = no\n"
            "rtc_localtime = si\n"
            "sound = sb16\n"
            "nic = ne2k_pci\n"
            "video = std\n"
            f"floppy_path = {floppy}\n",
            encoding="utf-8",
        )
        custom = templates_mod.load_templates(custom_dir)
        custom_config = custom[0].build_config() if custom else None
        check(
            OK
            if custom_config is not None
            and custom_config.ram_mb == 64
            and custom_config.machine == "pc"
            and custom_config.cpu == "486"
            and not custom_config.acpi
            and custom_config.rtc_localtime
            and custom_config.floppy_path == str(floppy)
            else FAIL,
            "Plantilla propia",
            custom[0].id if custom else "no cargada",
        )
        os.environ["VIBECBOX_TEMPLATES"] = str(custom_dir)
        try:
            env_templates = templates_mod.load_templates()
        finally:
            os.environ.pop("VIBECBOX_TEMPLATES", None)
        check(
            OK
            if [template.id for template in env_templates] == ["mi-sistema"]
            else FAIL,
            "Plantillas por entorno",
            ", ".join(t.id for t in env_templates) or "ninguna",
        )
        (custom_dir / "rota.ini").write_text(
            "[plantilla]\nid = rota\nnombre = Rota\n[maquina]\nclave_rara = 1\n",
            encoding="utf-8",
        )
        try:
            templates_mod.parse_template(custom_dir / "rota.ini")
        except templates_mod.TemplateError as exc:
            check(OK, "Plantilla rota rechazada", str(exc)[:60])
        else:
            check(FAIL, "Plantilla rota rechazada", "no lanzó TemplateError")

    # -------------------------------------------------------------------- #
    # Informe
    # -------------------------------------------------------------------- #
    width = max(len(label) for _, label, _ in rows) + 2
    line = "=" * 84
    print(line)
    print("vibecBox :: test_qemu — argumentos VirtIO y discos qcow2")
    print(line)
    for status, label, detail in rows:
        print(f"[{status:<4}] {label:<{width}} {detail}")
    print("-" * 84)

    counts = {s: sum(1 for row in rows if row[0] == s) for s in (OK, WARN, FAIL)}
    print(f"Resultado: {counts[OK]} OK · {counts[WARN]} WARN · {counts[FAIL]} FAIL")
    return 1 if counts[FAIL] else 0


if __name__ == "__main__":
    raise SystemExit(main())
