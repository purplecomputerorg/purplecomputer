# Rehearsing an install in a VM as a specific laptop

How to check a built ISO against a laptop you don't have: QEMU poses as the model, with the same kind of drive, and you install through the Parent Menu as a parent would. `scripts/vm.sh` (`just vm`) is the everyday VM; this guide is for the cases it doesn't cover: a model name, a UFS or 4096-byte-sector drive, or Secure Boot on.

## What a VM can and cannot show

Can: which kernel the router picks for a model, whether the live system and the installer see the drive, what the installer writes, and whether the installed system starts.

Cannot: sound and other real devices, and the laptop maker's firmware. QEMU's firmware (OVMF) is the open reference, so a pass says our side is right, not that a vendor quirk is absent.

## The pieces

All runs use `-enable-kvm -machine q35 -cpu host -m 4G`, the firmware pair from QEMU's share directory (`edk2-x86_64-code.fd` plus a writable copy of `edk2-i386-vars.fd`), and the ISO as a USB drive:

```
-device qemu-xhci,id=xhci
-drive if=none,id=key,format=raw,readonly=on,file=$ISO
-device usb-storage,drive=key,bus=xhci.0,removable=on,bootindex=0
-device usb-kbd,bus=xhci.0
```

- **Model name:** `-smbios "type=1,manufacturer=HP,product=HP Laptop 14-ep2xxx"`. This is the field the router matches and Support Info shows.
- **UFS drive (4096-byte sectors):** `-device ufs,id=ufs0 -drive if=none,id=lu,file=disk.img,format=raw -device ufs-lu,drive=lu,bus=ufs0,lun=0`.
- **4096-byte-sector NVMe:** `-device nvme,drive=nv,serial=x,logical_block_size=4096,physical_block_size=4096,bootindex=0`.
- **Secure Boot on:** `-machine q35,smm=on -global driver=cfi.pflash01,property=secure,value=on`, `edk2-x86_64-secure-code.fd`, and a vars file with the Microsoft keys enrolled: `virt-fw-vars --input edk2-i386-vars.fd --output vars-sb.fd --enroll-redhat --secure-boot` (from the `virt-firmware` Python package).
- **A laptop that only trusts Windows (new HPs):** build the vars file from named certificates instead of `--enroll-redhat`: `--set-pk`, `--add-kek` and `--add-db` with the `.der` files from github.com/microsoft/secureboot_objects. With only "Windows UEFI CA 2023" and "Microsoft Windows Production PCA 2011" in `db`, OVMF refuses the Key with "Access Denied", as the real laptop does.
- **Driving it:** `-display none -monitor unix:mon.sock,server,nowait -daemonize`, then `sendkey` and `screendump` over the socket with `socat`. `sendkey esc 4000` is a held Esc (Parent Menu). Parent Menu, Open Terminal gives a shell for `uname -r` and `lsblk -o NAME,SIZE,LOG-SEC`.

## Two limits to work around

- **OVMF has no UFS driver**, so the firmware cannot start an installed system from the emulated UFS drive (it drops to the UEFI shell). Split the restart check in two: attach the same disk image as a 4096-byte-sector NVMe drive to test firmware, shim, GRUB and the boot partition; and boot the installed kernel and initrd directly (`-kernel`, `-initrd`, `root=UUID=...`) with the image attached as UFS to test that the initrd finds its root.
- **Reading the installed disk without root:** the boot partition starts at 1MiB (`mdir -i disk.img@@1M -/ ::`), root at 513MiB (`debugfs -R "ls /boot" "disk.img?offset=537919488"`, `dump -p` to copy files out).

## Record: build 2.0.1450, 2026-12-23

Run for the HP 14-ep2 (Intel N150, UFS storage) fixes: the newer-kernel route, `ufshcd-pci` in the initrd, and the boot partition remade on 4096-byte-sector drives.

Before the fix, with the kernel and initrd from build 2.0.1448: root on NVMe was found, root on UFS was not ("UUID does not exist"), and adding `ufshcd-pci.ko` to that initrd was enough to find it. A FAT made with 512-byte sectors would not mount on the UFS drive ("logical sector size too small for device").

| Check on 2.0.1450 | Result |
|---|---|
| Live boot as HP Laptop 14-ep2xxx | Kernel 6.18.45 t2 |
| Live system sees the UFS drive | Yes, 4096-byte sectors |
| Install through the Parent Menu onto UFS | "All done!" |
| Boot partition after install | FAT with 4096-byte sectors; `/EFI/BOOT`, `/EFI/purple`, `/EFI/Microsoft/Boot` all written |
| Restart through OVMF, image as 4096-byte-sector NVMe | Purple starts |
| Installed 6.18 kernel, image as UFS | Root and `/boot/efi` mounted |
| Installed 6.8 kernel, image as UFS | Root and `/boot/efi` mounted |
| Ordinary laptop (other model name, 512-byte-sector SATA): install, restart | Purple starts on kernel 6.8, `/boot/efi` mounted |
| HP Laptop 14-ep2xxx with Secure Boot on (standard Microsoft keys, which the real laptop may not have) | Boots the signed 6.8 kernel (lockdown: integrity) |

Not covered: sound, HP firmware starting from real UFS, and Apple firmware on the 4096-byte-sector NVMe in Touch Bar Macs, whose installs now also get the remade boot partition.
