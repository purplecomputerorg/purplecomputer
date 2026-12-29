#!/usr/bin/env bash
# Build PurpleOS Golden Image
# This creates a complete, bootable PurpleOS system as a disk image

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/config.sh"
UBUNTU_MIRROR="${UBUNTU_MIRROR:-http://archive.ubuntu.com/ubuntu}"

# PURPLE_ARCH=i386: install-only image for 32-bit CPUs, Debian trixie userland
# with bookworm's i386 kernel. See docs/plans/hardware-coverage.md.
# PURPLE_ARCH=arm64: Raspberry Pi SD card image, Debian trixie userland with
# Raspberry Pi's kernel and firmware. See docs/plans/raspberry-pi.md.
PURPLE_ARCH="${PURPLE_ARCH:-amd64}"
# Per-image switches; the rest of the script reads these instead of PURPLE_ARCH.
BOOT=efi              # efi: shim/GRUB golden image + live squashfs. pi: SD card image
GLAMOR=1              # 0 where the GPU can't run glamor (Intel 945)
PIPER=1               # 0 where onnxruntime has no wheels (i686)
MODULES_EXTRA=1       # Ubuntu splits most drivers into linux-modules-extra
MODULE_CHECKS="i915 amdgpu snd_hda_intel"
SOUND_MODULE_DIR=kernel/sound/pci
# PC firmware tooling (GRUB, EFI variables, SMBIOS); a Pi has none of those
BOOT_TOOL_PKGS="efibootmgr grub-pc-bin grub2-common dosfstools"
BOOT_TOOL_CMDS="grub-install efibootmgr dmidecode mkfs.vfat"
BOOT_TOOL_PATHS=/usr/lib/grub/i386-pc
UKI_CMDS=""
UKI_PATHS=""
if [ "$PURPLE_ARCH" = "i386" ] || [ "$PURPLE_ARCH" = "arm64" ]; then
    BUILD_DIR="${BUILD_DIR}/${PURPLE_ARCH}"
    DIST=trixie
    MIRROR=http://deb.debian.org/debian
    SECURITY_SRC="http://security.debian.org/debian-security trixie-security"
    COMPONENTS="main non-free-firmware"
    KERNEL_PKG=""
    MODULES_EXTRA=0
fi
if [ "$PURPLE_ARCH" = "i386" ]; then
    FIRMWARE_PKGS="firmware-intel-graphics firmware-nvidia-graphics firmware-amd-graphics firmware-intel-sound firmware-sof-signed firmware-cirrus firmware-realtek"
    ARCH_PKGS="busybox"
    SETARCH=linux32  # so pip sees platform_machine=i686 under the 64-bit build kernel
    GLAMOR=0
    PIPER=0
elif [ "$PURPLE_ARCH" = "arm64" ]; then
    BOOT=pi
    # Pi 4 family (kernel8.img) and Pi 5 family (kernel_2712.img); the firmware picks
    PI_KERNEL_PKGS="raspi-firmware linux-image-rpi-v8 linux-image-rpi-2712"
    FIRMWARE_PKGS=""
    # overlayroot: read-only system with a RAM overlay, since the power cord is the off switch.
    # Its initramfs hook copies mke2fs, so e2fsprogs must land in the same install.
    ARCH_PKGS="busybox e2fsprogs overlayroot"
    SETARCH=""
    MODULE_CHECKS="vc4 v3d"
    SOUND_MODULE_DIR=kernel/sound
    BOOT_TOOL_PKGS=""
    BOOT_TOOL_CMDS=""
    BOOT_TOOL_PATHS=""
else
    UKI_CMDS=ukify
    UKI_PATHS=/usr/lib/systemd/boot/efi/linuxx64.efi.stub
    DIST=noble
    MIRROR="$UBUNTU_MIRROR"
    SECURITY_SRC="$UBUNTU_MIRROR noble-security"
    COMPONENTS="main universe"
    KERNEL_PKG=linux-image-generic
    FIRMWARE_PKGS="linux-firmware firmware-sof-signed"
    # hwe-hwdb: udev quirks for newer laptop keyboards. ukify + the systemd-boot
    # stub build the Mac UKI at install time (install.sh Layer 7).
    ARCH_PKGS="casper systemd-hwe-hwdb systemd-ukify systemd-boot-efi"
    SETARCH=""
fi

# t2linux kernel for 2018-2020 Macs (apple-bce: keyboard, trackpad, audio).
# Unsigned, so it ships beside the signed stock kernel; config/grub/purple-router.cfg picks.
T2_KERNEL_URL="https://github.com/t2linux/T2-Debian-and-Ubuntu-Kernel/releases/download/v6.18.45-1/linux-image-6.18.45-1-t2-noble_6.18.45-1_amd64.deb"
T2_KERNEL_SHA256="f56b1d5811cd251fcafde74129377b8f8c6450817a31022a13bcd700b102e8ba"
T2_AUDIO_URL="https://github.com/AdityaGarg8/t2-ubuntu-repo/releases/download/noble/apple-t2-audio-config_0.5.2-noble_amd64.deb"
T2_AUDIO_SHA256="8a981f1b2c39504174c8b6d778bdcd40d3d2bec5c7f7157e18fa018421d5edb6"
# Patched speaker drivers for 2016-2017 Macs, built against the image's kernel.
# scripts/purple-mac-audio.sh loads them only on the models in purple-variants.cfg.
CS4208_DRIVER_URL="https://codeload.github.com/leifliddy/macbook12-audio-driver/tar.gz/4cdfcdbac2db3f300cc45d9679cfd21df6590a8a"
CS4208_DRIVER_SHA256="1da62e4a80332240977fb37424853b7992516d00236cc3b86b0809efbd6d92e3"
CS8409_DRIVER_URL="https://codeload.github.com/davidjo/snd_hda_macbookpro/tar.gz/89b22ff90b86468b186706861dd18663562defa7"
CS8409_DRIVER_SHA256="da831e4616f69af02b09d0d938f9ea1bc26f2a0dd16010c6004cc512b0619110"
RPI_KEYRING_URL="http://archive.raspberrypi.com/debian/pool/main/r/raspberrypi-archive-keyring/raspberrypi-archive-keyring_2025.1+rpt1_all.deb"
RPI_KEYRING_SHA256="2e727149d7acb8cc7f604e66d0049161039c8aa1eaf1175e54f9e69d963d60e4"

GOLDEN_IMAGE="${BUILD_DIR}/purple-os.img"
GOLDEN_COMPRESSED="${BUILD_DIR}/purple-os.img.zst"
IMAGE_SIZE_MB=8192
MOUNT_DIR="${BUILD_DIR}/mnt-golden"
# Pi card layout (MiB): boot, system, then kid data. Fits an 8GB card.
PI_BOOT_MB=512
PI_DATA_MB=1024
[ "$BOOT" != pi ] || IMAGE_SIZE_MB=6144

# Colors
GREEN='\033[0;32m'
RED='\033[0;31m'
NC='\033[0m'
log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }

# Fast build: use minimal compression for faster iteration
if [ "${FAST_BUILD:-0}" = "1" ]; then
    ZSTD_LEVEL=1
    SQUASHFS_LEVEL=1
    XZ_LEVEL=1
    log_info "FAST BUILD: using minimal compression"
else
    ZSTD_LEVEL=19
    SQUASHFS_LEVEL=19
    XZ_LEVEL=6
fi

# Track the loop device so cleanup can find it
LOOP_DEV=""

cleanup_build() {
    # Tear down mounts, kpartx mappings, and loop devices from this or previous builds.
    # Safe to call multiple times (every step is idempotent).
    log_info "Cleaning up stale mounts and loop devices..."

    # Unmount anything under the mount dir
    if [ -d "$MOUNT_DIR" ]; then
        for mp in "$MOUNT_DIR/dev/pts" "$MOUNT_DIR/dev" "$MOUNT_DIR/sys" "$MOUNT_DIR/proc" "$MOUNT_DIR/boot/efi" "$MOUNT_DIR/boot/firmware" "$MOUNT_DIR" "$BUILD_DIR/mnt-data"; do
            mountpoint -q "$mp" 2>/dev/null && umount -l "$mp" 2>/dev/null || true
        done
    fi

    # Remove kpartx mappings and detach loop devices associated with our image
    for loop in $(losetup -j "$GOLDEN_IMAGE" 2>/dev/null | cut -d: -f1); do
        kpartx -dv "$loop" 2>/dev/null || true
        losetup -d "$loop" 2>/dev/null || true
    done

    # Also clean up the tracked loop device (in case the image file was already deleted)
    if [ -n "$LOOP_DEV" ] && losetup "$LOOP_DEV" &>/dev/null; then
        kpartx -dv "$LOOP_DEV" 2>/dev/null || true
        losetup -d "$LOOP_DEV" 2>/dev/null || true
    fi
}

# Clean up on exit (success or failure) so failed builds never leave stale state
trap cleanup_build EXIT

# Copies a sha256-pinned download into the chroot's /tmp as $3 (default: the URL's basename).
fetch_pinned() {
    local url="$1" sha="$2" name="${3:-$(basename "$1")}"
    # Cached only once the hash matches, so a dropped transfer never wedges later builds
    if ! echo "$sha  $BUILD_DIR/$name" | sha256sum -c --quiet &>/dev/null; then
        curl -fsSL "$url" -o "$BUILD_DIR/$name.part"
        echo "$sha  $BUILD_DIR/$name.part" | sha256sum -c --quiet
        mv "$BUILD_DIR/$name.part" "$BUILD_DIR/$name"
    fi
    cp "$BUILD_DIR/$name" "$MOUNT_DIR/tmp/$name"
}

install_pinned_deb() {
    local name
    name="$(basename "$1")"
    fetch_pinned "$1" "$2"
    chroot "$MOUNT_DIR" dpkg -i "/tmp/$name"
    rm -f "$MOUNT_DIR/tmp/$name"
}

# Builds one patched codec module ($3, e.g. snd-hda-codec-cirrus) from a pinned
# driver tarball whose $4 prepares build/hda from Ubuntu's kernel source.
build_mac_audio_module() {
    local url="$1" sha="$2" module="$3" prepare="$4" dir="/tmp/mac-audio-$3"
    fetch_pinned "$url" "$sha" "$module.tar.gz"
    mkdir -p "$MOUNT_DIR$dir"
    tar -xzf "$MOUNT_DIR/tmp/$module.tar.gz" -C "$MOUNT_DIR$dir" --strip-components=1
    chroot "$MOUNT_DIR" bash -c "cd $dir && $prepare"
    # Ubuntu's 6.8 backports 6.12's struct hda_quirk; the drivers pick their type by version number
    ! grep -q '^struct hda_quirk {' "$MOUNT_DIR$dir/build/hda/hda_local.h" || sed -i \
        's/struct snd_pci_quirk\b/struct hda_quirk/g' "$MOUNT_DIR$dir"/build/hda/patch_cirrus*.[ch] "$MOUNT_DIR$dir"/build/hda/patch_cs8409*.[ch]
    chroot "$MOUNT_DIR" make -C "$dir" KERNELRELEASE="$KVER"
    install -D -m 0644 "$MOUNT_DIR$dir/build/hda/$module.ko" "$MOUNT_DIR/opt/purple/modules/$KVER/${module//-/_}.ko"
    rm -rf "$MOUNT_DIR$dir" "$MOUNT_DIR/tmp/$module.tar.gz"
}

# 2016-2017 Macs: guides/mac-audio.md. Fails the build rather than ship without them.
install_mac_audio() {
    local src_pkg="linux-source-${KVER%%-*}" src_ver ko
    log_info "Building patched Mac speaker drivers for $KVER..."
    src_ver=$(chroot "$MOUNT_DIR" dpkg-query -W -f='${Version}' "linux-modules-$KVER")
    chroot "$MOUNT_DIR" apt-get install -y "linux-headers-$KVER" "$src_pkg=$src_ver" patch bzip2
    # The drivers look for the tarball at the top of /usr/src
    [ -e "$MOUNT_DIR/usr/src/$src_pkg.tar.bz2" ] || ln -s "$src_pkg/$src_pkg.tar.bz2" "$MOUNT_DIR/usr/src/$src_pkg.tar.bz2"
    build_mac_audio_module "$CS4208_DRIVER_URL" "$CS4208_DRIVER_SHA256" snd-hda-codec-cirrus \
        "./prepare.cirrus.driver.sh $KVER"
    build_mac_audio_module "$CS8409_DRIVER_URL" "$CS8409_DRIVER_SHA256" snd-hda-codec-cs8409 \
        "./install.cirrus.driver.pre617.sh -k $KVER -d"
    for ko in "$MOUNT_DIR/opt/purple/modules/$KVER"/*.ko; do
        if [ "$(chroot "$MOUNT_DIR" modinfo -F vermagic "${ko#"$MOUNT_DIR"}" | cut -d' ' -f1)" != "$KVER" ]; then
            echo "ERROR: $(basename "$ko") was not built for $KVER" >&2
            exit 1
        fi
    done
    rm -rf "$MOUNT_DIR/usr/src/$src_pkg.tar.bz2" "$MOUNT_DIR/var/cache/macbook12-audio-driver"
    chroot "$MOUNT_DIR" apt-get remove --purge -y --no-auto-remove "$src_pkg" "linux-headers-$KVER" \
        "linux-headers-${KVER%-generic}"
    install -m 0755 /purple-src/scripts/purple-mac-audio.sh "$MOUNT_DIR/usr/local/sbin/purple-mac-audio"
    cp /purple-src/config/modprobe/purple-mac-audio.conf "$MOUNT_DIR/etc/modprobe.d/"
    cp /purple-src/config/udev/91-purple-mac-audio.rules "$MOUNT_DIR/etc/udev/rules.d/"
    cp /purple-src/config/pulse/purple-softvol.conf "$MOUNT_DIR/usr/share/pulseaudio/alsa-mixer/profile-sets/"
    log_info "  Mac speaker drivers: $(ls "$MOUNT_DIR/opt/purple/modules/$KVER" | tr '\n' ' ')"
}

# Verify the lean hook actually ran, against the artifact: the first version
# of this hook shipped as a silent no-op because it targeted content the initrd
# never had. Check for what we KNOW rides along when the hook is broken, and
# log the size so build logs show drift.
verify_lean_initrd() {
    local kver="$1"
    if chroot "$MOUNT_DIR" lsinitramfs "/boot/initrd.img-$kver" \
        | grep -qE 'kernel/drivers/net/|kernel/drivers/gpu/|firmware/nvidia/|firmware/mellanox/'; then
        echo "ERROR: initrd.img-$kver still contains net/gpu modules or their firmware (lean-initrd hook did not run)"
        exit 1
    fi
    if [ "$BOOT" != pi ] && ! chroot "$MOUNT_DIR" lsinitramfs "/boot/initrd.img-$kver" | grep -q '/fs/exfat/exfat\.ko'; then
        echo "ERROR: initrd.img-$kver has no exfat module, so the initramfs cannot write PURPLE-LOG"
        exit 1
    fi
    if [ "$PURPLE_ARCH" = amd64 ] && ! chroot "$MOUNT_DIR" lsinitramfs "/boot/initrd.img-$kver" | grep -q '/ufs/host/ufshcd-pci\.ko'; then
        echo "ERROR: initrd.img-$kver has no ufshcd-pci module, so an install on UFS storage cannot boot"
        exit 1
    fi
    log_info "Initrd size ($kver): $(du -h "$MOUNT_DIR/boot/initrd.img-$kver" | cut -f1) (net + gpu modules and unreferenced firmware excluded)"
}

# shim (Microsoft-signed) -> GRUB (Canonical-signed) -> kernel (Canonical-signed).
# Downloaded rather than installed: grub-install's postinst fails in a chroot
# and would fight the manual EFI layout. Also saved for the ISO's EFI partition.
install_signed_boot_chain() {
    if ! chroot "$MOUNT_DIR" bash -c 'cd /tmp && apt-get download shim-signed grub-efi-amd64-signed'; then
        echo "ERROR: Failed to download signed boot packages"
        exit 1
    fi

    # Extract signed binaries from downloaded debs
    EXTRACT_DIR="$MOUNT_DIR/tmp/boot-extract"
    mkdir -p "$EXTRACT_DIR"
    for deb in "$MOUNT_DIR/tmp/"shim-signed_*.deb "$MOUNT_DIR/tmp/"grub-efi-amd64-signed_*.deb; do
        [ -f "$deb" ] && dpkg -x "$deb" "$EXTRACT_DIR"
    done

    # Find signed binaries (follow symlinks, skip .previous versions)
    SHIM_SRC=$(find "$EXTRACT_DIR" -name "shimx64.efi.signed*" ! -name "*.previous" 2>/dev/null | head -1)
    GRUB_SRC=$(find "$EXTRACT_DIR" -name "grubx64.efi.signed" 2>/dev/null | head -1)
    MMX64_SRC=$(find "$EXTRACT_DIR" -iname "mmx64.efi*" ! -name "*.previous" 2>/dev/null | head -1)

    if [ -z "$SHIM_SRC" ] || [ -z "$GRUB_SRC" ]; then
        echo "ERROR: Could not find signed boot binaries"
        echo "  Shim: $SHIM_SRC"
        echo "  GRUB: $GRUB_SRC"
        ls -laR "$EXTRACT_DIR/usr/lib/" 2>/dev/null
        exit 1
    fi

    # BOOTX64.EFI = shim (UEFI spec fallback path, all firmware checks this)
    cp -L "$SHIM_SRC" "$MOUNT_DIR/boot/efi/EFI/BOOT/BOOTX64.EFI"
    # grubx64.efi = signed GRUB (shim loads this from same directory)
    cp -L "$GRUB_SRC" "$MOUNT_DIR/boot/efi/EFI/BOOT/grubx64.efi"
    # mmx64.efi = MOK Manager (shim loads this for key enrollment if needed)
    if [ -n "$MMX64_SRC" ]; then
        cp -L "$MMX64_SRC" "$MOUNT_DIR/boot/efi/EFI/BOOT/mmx64.efi"
    fi
    log_info "  Shim: $(basename "$SHIM_SRC")"
    log_info "  GRUB: $(basename "$GRUB_SRC")"
    log_info "  MOK:  $([ -n "$MMX64_SRC" ] && basename "$MMX64_SRC" || echo 'not found (optional)')"

    # Save signed binaries for remaster script (ISO's EFI partition needs them too)
    cp -L "$SHIM_SRC" "$BUILD_DIR/signed-efi/BOOTX64.EFI"
    cp -L "$GRUB_SRC" "$BUILD_DIR/signed-efi/grubx64.efi"
    [ -n "$MMX64_SRC" ] && cp -L "$MMX64_SRC" "$BUILD_DIR/signed-efi/mmx64.efi"

    # Clean up downloaded debs and extracted files
    rm -rf "$EXTRACT_DIR" "$MOUNT_DIR/tmp/"shim-signed_*.deb "$MOUNT_DIR/tmp/"grub-efi-amd64-signed_*.deb
}

# Kernel command line for every image: GRUB's purple-cmdline.cfg and the Pi's cmdline.txt.
PURPLE_CMDLINE="ro quiet loglevel=3 systemd.show_status=true vt.global_cursor_default=0 console=tty2 console=ttyS0,115200n8 vt.default_red=0x2d,0xaa,0x00,0xaa,0x00,0xaa,0x00,0xaa,0x55,0xff,0x55,0xff,0x55,0xff,0x55,0xff vt.default_grn=0x1b,0x00,0xaa,0x55,0x00,0x00,0xaa,0xaa,0x55,0x55,0xff,0xff,0x55,0x55,0xff,0xff vt.default_blu=0x4e,0x00,0x00,0x00,0xaa,0xaa,0xaa,0xaa,0x55,0x55,0x55,0x55,0xff,0xff,0xff,0xff"

setup_efi_boot() {
    # Use Ubuntu's signed boot chain (shim → GRUB → kernel) for Secure Boot compatibility.
    # We download the signed binaries and set them up manually, rather than running
    # grub-install which doesn't work in a container/chroot build environment.

    # One GRUB config for the installed system, copied to the ESP (/EFI/ubuntu,
    # the signed GRUB's prefix) and kept in /boot/grub for the BIOS path. It
    # never scans for the root partition: $root is the partition GRUB was
    # loaded from (the ESP under UEFI, root under BIOS) and the layout is
    # fixed (p1 ESP, p2 root), so root is gpt2 of that same disk whatever
    # number the firmware gave it (a media-less SD reader takes hd0 on 13"
    # MacBook Airs, and every `search` probed it). The kernel command line
    # lives in purple-cmdline.cfg so install.sh can hand the same line to the
    # Mac UKI (see install.sh Layer 7). See docs/plans/macbook5-slow-boot.md.
    log_info "Creating GRUB configuration..."
    mkdir -p "$MOUNT_DIR/boot/grub"
    cp /purple-src/config/grub/purple-router.cfg /purple-src/config/grub/purple-variants.cfg "$MOUNT_DIR/boot/grub/"
    cat > "$MOUNT_DIR/boot/grub/purple-cmdline.cfg" <<EOF
# Kernel command line shared by grub.cfg (source) and the Mac UKI (install.sh).
# root= is rewritten to the partition UUID at install time.
set purple_root_arg="root=LABEL=PURPLE_ROOT"
set purple_cmdline="$PURPLE_CMDLINE"
EOF
    cat > "$MOUNT_DIR/boot/grub/grub.cfg" <<'EOF'
# PurpleOS GRUB configuration (same file on the ESP and in /boot/grub)
set timeout=0
set default=0

# Root is gpt2 of the disk GRUB was loaded from; `search` only if that
# layout assumption fails (it scans every device, slowly on Apple EFI).
insmod regexp
regexp --set=1:purple_disk '^([^,]+)' "$root"
set root=($purple_disk,gpt2)
if [ ! -f /boot/vmlinuz ]; then
    search --no-floppy --file /boot/vmlinuz --set=root
fi
if [ ! -f /boot/vmlinuz ]; then
    echo ""
    echo "Purple Computer could not start."
    echo ""
    echo "The boot files were not found."
    echo "This usually means installation"
    echo "did not complete successfully."
    echo ""
    echo "Please reinstall or contact support."
    echo ""
    echo "(Technical: root partition not found)"
    echo ""
    sleep 10
fi

source /boot/grub/purple-cmdline.cfg
source /boot/grub/purple-router.cfg
# Installed kernels are always the right arch, so a variant this image lacks
# (the i386 image has no vmlinuz-i386) means the stock kernel
if [ ! -f /boot/vmlinuz$purple_variant ]; then
    set purple_variant=""
    set purple_args=""
fi

menuentry "PurpleOS" {
    echo "Starting Purple Computer..."
    linux /boot/vmlinuz$purple_variant $purple_args $purple_root_arg $purple_cmdline
    initrd /boot/initrd.img$purple_variant
}

menuentry "PurpleOS (recovery mode)" {
    linux /boot/vmlinuz$purple_variant $purple_args $purple_root_arg ro single console=tty0 console=ttyS0,115200n8
    initrd /boot/initrd.img$purple_variant
}
EOF

    # Unversioned names for grub.cfg. $KVER is the stock kernel; the T2 kernel has its own -t2 links.
    ln -sf "vmlinuz-$KVER" "$MOUNT_DIR/boot/vmlinuz"
    ln -sf "initrd.img-$KVER" "$MOUNT_DIR/boot/initrd.img"
    log_info "  Kernel version: $KVER"


    # Set up Secure Boot compatible UEFI boot chain
    # shim (Microsoft-signed) → GRUB (Canonical-signed) → kernel (Canonical-signed)
    # See CLAUDE.md "UEFI Boot and Hardware Compatibility" for the multi-path strategy
    log_info "Setting up Secure Boot boot chain..."
    mkdir -p "$MOUNT_DIR/boot/efi/EFI/BOOT"

    rm -rf "$BUILD_DIR/signed-efi"
    mkdir -p "$BUILD_DIR/signed-efi"
    [ "$PURPLE_ARCH" = "i386" ] || install_signed_boot_chain

    # BOOTIA32.EFI for 32-bit UEFI (2006-2008 Macs, Bay Trail; no Secure Boot
    # there, so unsigned is fine). Same prefix as the signed x64 GRUB, so it
    # reads the same /EFI/ubuntu/grub.cfg. Modules are built in: once that
    # config points $prefix at a disk with no i386-efi tree, nothing else loads.
    grub-mkimage -O i386-efi -p /EFI/ubuntu -o "$BUILD_DIR/signed-efi/BOOTIA32.EFI" \
        normal configfile linux search search_fs_file search_label search_fs_uuid part_gpt part_msdos \
        fat ext2 iso9660 regexp cpuid smbios setpci test echo sleep halt true minicmd efifwsetup all_video efi_gop efi_uga gfxterm
    cp "$BUILD_DIR/signed-efi/BOOTIA32.EFI" "$MOUNT_DIR/boot/efi/EFI/BOOT/"

    # The signed GRUB (and BOOTIA32.EFI) has prefix=/EFI/ubuntu compiled in and
    # sources grub.cfg from there, whichever directory shim loaded it from.
    mkdir -p "$MOUNT_DIR/boot/efi/EFI/ubuntu/x86_64-efi"
    cp "$MOUNT_DIR/boot/grub/grub.cfg" "$MOUNT_DIR/boot/efi/EFI/ubuntu/grub.cfg"
    # The router reads the graphics chip with setpci, which the signed GRUB
    # does not have built in (the Key carries it in /boot/grub/x86_64-efi).
    cp /usr/lib/grub/x86_64-efi/setpci.mod "$MOUNT_DIR/boot/efi/EFI/ubuntu/x86_64-efi/"
}

prune_firmware() {
    # Prune firmware: keep only what laptops need for display and sound.
    # Removes ~400MB of WiFi, Bluetooth, enterprise networking, and legacy firmware.
    # The kernel logs "firmware not found" for missing hardware and continues normally.
    log_info "Pruning firmware (keeping GPU and sound only)..."
    FIRMWARE_DIR="$MOUNT_DIR/lib/firmware"
    FIRMWARE_KEEP="$BUILD_DIR/firmware-keep"
    mkdir -p "$FIRMWARE_KEEP"

    # GPU display firmware: i915/amdgpu/nvidia/radeon (radeon covers pre-2016
    # AMD GPUs and APUs on the radeon driver; nouveau reads from nvidia/).
    # intel: misc Intel firmware including intel/sof from firmware-sof-signed
    # (DSP audio; without it DMIC laptops probe no sound card).
    # cirrus/realtek: audio codec blobs (T2 Macs, many ThinkPads/Dells/HPs);
    # missing them makes the audio probe slow or blocking on some hardware.
    FIRMWARE_KEEP_DIRS="i915 amdgpu nvidia radeon intel cirrus realtek"
    for dir in $FIRMWARE_KEEP_DIRS; do
        [ -d "$FIRMWARE_DIR/$dir" ] && mv "$FIRMWARE_DIR/$dir" "$FIRMWARE_KEEP/"
    done
    # Keep loose files in firmware root (some drivers expect files here)
    find "$FIRMWARE_DIR" -maxdepth 1 -type f -exec mv {} "$FIRMWARE_KEEP/" \;

    # Remove everything else and restore kept firmware
    rm -rf "$FIRMWARE_DIR"/*
    mv "$FIRMWARE_KEEP"/* "$FIRMWARE_DIR/"
    rmdir "$FIRMWARE_KEEP"

    # Regression guard: every kept dir must survive the prune. intel/sof extra
    # because missing SOF firmware means silent no-sound-card failures.
    for dir in $FIRMWARE_KEEP_DIRS intel/sof; do
        if [ ! -d "$FIRMWARE_DIR/$dir" ]; then
            echo "ERROR: firmware $dir missing after prune"
            exit 1
        fi
    done

    log_info "Firmware pruned. Remaining: $(du -sh "$FIRMWARE_DIR" | cut -f1)"
}

build_live_squashfs() {
    # Create squashfs for live boot (same root filesystem, different packaging)
    log_info "Creating live boot squashfs..."
    SQUASHFS_OUT="${BUILD_DIR}/filesystem.squashfs"
    rm -f "$SQUASHFS_OUT"
    mksquashfs "$MOUNT_DIR" "$SQUASHFS_OUT" \
        -comp zstd \
        -Xcompression-level $SQUASHFS_LEVEL \
        -noappend \
        -wildcards \
        -e 'boot/efi' 'proc/*' 'sys/*' 'dev/*'

    # Record uncompressed size (required by casper)
    du -sx --block-size=1 "$MOUNT_DIR" | cut -f1 > "${BUILD_DIR}/filesystem.size"

    log_info "  Squashfs: $(du -h "$SQUASHFS_OUT" | cut -f1)"
    log_info "  Uncompressed: $(cat "${BUILD_DIR}/filesystem.size") bytes"
}

# /home/purple is its own partition on the Pi (see the fstab above): seed it
# with the home the build made, plus the directory /var/log/purple binds to.
populate_pi_data() {
    local data="$BUILD_DIR/mnt-data"
    mkdir -p "$MOUNT_DIR/home/purple/.log" "$MOUNT_DIR/var/log/purple"
    chown 1000:1000 "$MOUNT_DIR/home/purple/.log"
    mkdir -p "$data"
    mount "/dev/mapper/${LOOP_NAME}p3" "$data"
    cp -a "$MOUNT_DIR/home/purple/." "$data/"
    chown --reference="$MOUNT_DIR/home/purple" "$data"
    chmod --reference="$MOUNT_DIR/home/purple" "$data"
    umount "$data"
    log_info "Pi data partition seeded from /home/purple"
}

# The card image goes straight to the output dir: Raspberry Pi Imager flashes .img.xz as is.
publish_pi_image() {
    local out
    out="$(planned_build_stem "$git_hash" purple-pi).img.xz"
    mkdir -p "$OUTPUT_DIR"
    log_info "Compressing Pi image..."
    xz -"$XZ_LEVEL" -T0 -c "$GOLDEN_IMAGE" > "$out.part"
    mv "$out.part" "$out"
    echo "$build_version" > "$out.version"
    rm -f "$GOLDEN_IMAGE"
    log_info "✓ Pi image ready: $out ($(du -h "$out" | cut -f1))"
}

# The Pi firmware reads config.txt and cmdline.txt from the FAT partition and
# picks kernel8.img (Pi 4, 400) or kernel_2712.img (Pi 5, 500) itself.
setup_pi_boot() {
    local fw="$MOUNT_DIR/boot/firmware" f
    cp /purple-src/config/pi/config.txt "$fw/config.txt"
    # rw, not ro: with ro, overlayroot remounts its overlay read-only for systemd to
    # flip back, and newer kernels refuse that ("No changes allowed in reconfigure"),
    # which left /var/lib read-only and logind dead. The SD card stays read-only below.
    echo "root=LABEL=PURPLE_ROOT rootfstype=ext4 rootwait overlayroot=tmpfs:recurse=0 rw ${PURPLE_CMDLINE#ro }" > "$fw/cmdline.txt"
    # No RTC: systemd starts the clock at this file's date, not its own older build date
    touch "$MOUNT_DIR/usr/lib/clock-epoch"
    # A card one board family can't boot must fail the build, not ship
    for f in kernel8.img kernel_2712.img initramfs8 initramfs_2712 start4.elf fixup4.dat \
             bcm2711-rpi-4-b.dtb bcm2711-rpi-400.dtb bcm2712-rpi-5-b.dtb bcm2712-rpi-500.dtb \
             overlays/vc4-kms-v3d.dtbo overlays/disable-wifi.dtbo overlays/disable-bt.dtbo; do
        if [ ! -e "$fw/$f" ]; then
            echo "ERROR: /boot/firmware/$f missing"
            ls -la "$fw"
            exit 1
        fi
    done
    log_info "Pi boot partition ready: $(du -sh "$fw" | cut -f1)"
}

main() {
    log_info "Building PurpleOS Golden Image..."

    if [ "$EUID" -ne 0 ]; then
        echo "This script must be run as root"
        exit 1
    fi

    # Clean up any leftover state from a previous failed build
    cleanup_build

    mkdir -p "$BUILD_DIR"

    # Create empty disk image
    log_info "Creating ${IMAGE_SIZE_MB}MB disk image..."
    dd if=/dev/zero of="$GOLDEN_IMAGE" bs=1M count="$IMAGE_SIZE_MB" status=progress
    sync

    # Create partition table
    log_info "Partitioning disk image..."
    if [ "$BOOT" = pi ]; then
        # MBR boots on every Pi 4 bootloader version; GPT needs a 2020+ EEPROM
        parted -s "$GOLDEN_IMAGE" mklabel msdos
        parted -s "$GOLDEN_IMAGE" mkpart primary fat32 4MiB "$((4 + PI_BOOT_MB))MiB"
        parted -s "$GOLDEN_IMAGE" mkpart primary ext4 "$((4 + PI_BOOT_MB))MiB" "$((IMAGE_SIZE_MB - PI_DATA_MB))MiB"
        parted -s "$GOLDEN_IMAGE" mkpart primary ext4 "$((IMAGE_SIZE_MB - PI_DATA_MB))MiB" 100%
    else
        parted -s "$GOLDEN_IMAGE" mklabel gpt
        parted -s "$GOLDEN_IMAGE" mkpart ESP fat32 1MiB 513MiB
        parted -s "$GOLDEN_IMAGE" set 1 esp on
        parted -s "$GOLDEN_IMAGE" mkpart primary ext4 513MiB 100%
    fi

    # Setup loop device with kpartx (more reliable in Docker)
    log_info "Setting up loop device..."
    LOOP_DEV=$(losetup -f --show "$GOLDEN_IMAGE")
    kpartx -av "$LOOP_DEV"

    # kpartx creates devices like /dev/mapper/loop0p1
    LOOP_NAME=$(basename "$LOOP_DEV")

    # Format partitions with labels (used in fstab)
    log_info "Formatting partitions..."
    if [ "$BOOT" = pi ]; then
        ESP_MOUNT=boot/firmware
        mkfs.vfat -F32 -n PURPLE_BOOT "/dev/mapper/${LOOP_NAME}p1"
        mkfs.ext4 -L PURPLE_DATA "/dev/mapper/${LOOP_NAME}p3"
    else
        ESP_MOUNT=boot/efi
        mkfs.vfat -F32 -n PURPLE_EFI "/dev/mapper/${LOOP_NAME}p1"
    fi
    mkfs.ext4 -L PURPLE_ROOT "/dev/mapper/${LOOP_NAME}p2"

    # Mount root partition
    mkdir -p "$MOUNT_DIR"
    mount "/dev/mapper/${LOOP_NAME}p2" "$MOUNT_DIR"
    mkdir -p "$MOUNT_DIR/$ESP_MOUNT"
    mount "/dev/mapper/${LOOP_NAME}p1" "$MOUNT_DIR/$ESP_MOUNT"

    # Install base system using debootstrap
    log_info "Installing base system with debootstrap..."
    debootstrap \
        --arch="$PURPLE_ARCH" \
        --variant=minbase \
        --include="${KERNEL_PKG:+$KERNEL_PKG,}"initramfs-tools,systemd,systemd-sysv,sudo,vim-tiny,less,python3 \
        "$DIST" \
        "$MOUNT_DIR" \
        "$MIRROR"

    # Mount virtual filesystems for chroot operations (required by apt-get, systemd, etc.)
    log_info "Mounting virtual filesystems for chroot..."
    mount --bind /proc "$MOUNT_DIR/proc"
    mount --bind /sys "$MOUNT_DIR/sys"
    mount --bind /dev "$MOUNT_DIR/dev"
    mount --bind /dev/pts "$MOUNT_DIR/dev/pts"

    # Install linux-modules-extra immediately, using debootstrap's sources.list
    # which points at the same base 'noble' repo. This guarantees the version matches
    # the kernel debootstrap installed. Must happen BEFORE we overwrite sources.list
    # with noble-updates (which has newer, non-matching versions).
    if [ "$PURPLE_ARCH" = "i386" ]; then
        echo "deb $MIRROR bookworm main" > "$MOUNT_DIR/etc/apt/sources.list.d/bookworm-kernel.list"
        printf 'Package: linux-image-*\nPin: release n=bookworm\nPin-Priority: 900\n' > "$MOUNT_DIR/etc/apt/preferences.d/bookworm-kernel"
    elif [ "$BOOT" = pi ]; then
        install_pinned_deb "$RPI_KEYRING_URL" "$RPI_KEYRING_SHA256"
        echo "deb [signed-by=/usr/share/keyrings/raspberrypi-archive-keyring.pgp] http://archive.raspberrypi.com/debian $DIST main" \
            > "$MOUNT_DIR/etc/apt/sources.list.d/raspi.list"
    fi
    chroot "$MOUNT_DIR" apt-get update
    [ "$PURPLE_ARCH" != "i386" ] || chroot "$MOUNT_DIR" apt-get install -y linux-image-686
    # Its kernel hooks copy kernels, initramfs, dtbs and overlays onto the mounted boot partition
    [ "$BOOT" != pi ] || chroot "$MOUNT_DIR" env DEBIAN_FRONTEND=noninteractive apt-get install -y $PI_KERNEL_PKGS
    KVER=$(ls "$MOUNT_DIR/lib/modules/" | head -1)
    log_info "Kernel from debootstrap: $KVER"
    [ "$MODULES_EXTRA" != 1 ] || chroot "$MOUNT_DIR" apt-get install -y "linux-modules-extra-$KVER"

    # Prevent debconf from prompting interactively inside the chroot.
    # Without this, packages like console-setup fail when their postinst
    # falls back to the Teletype frontend and gets empty answers.
    export DEBIAN_FRONTEND=noninteractive

    # Configure system
    log_info "Configuring PurpleOS..."

    # Set hostname
    echo "purplecomputer" > "$MOUNT_DIR/etc/hostname"
    echo "127.0.0.1 localhost purplecomputer" > "$MOUNT_DIR/etc/hosts"

    # Create fstab - critical for mounting root as read-write
    if [ "$BOOT" = pi ]; then
        # Root is read-only under overlayroot (recurse=0 leaves these mounts
        # writable). Everything Purple saves lives under /home/purple, so kid
        # data survives while system files never change. nofail: a damaged data
        # partition still boots Purple, with the image's own home and defaults.
        cat > "$MOUNT_DIR/etc/fstab" <<'FSTAB'
# PurpleOS filesystem table (Raspberry Pi)
LABEL=PURPLE_ROOT  /               ext4  defaults,noatime              0 0
LABEL=PURPLE_BOOT  /boot/firmware  vfat  ro,umask=0077,nofail          0 0
LABEL=PURPLE_DATA  /home/purple    ext4  defaults,noatime,nofail       0 2
/home/purple/.log  /var/log/purple none  bind,nofail,x-systemd.requires-mounts-for=/home/purple 0 0
tmpfs              /tmp            tmpfs defaults,nosuid,nodev         0 0
FSTAB
    else
        cat > "$MOUNT_DIR/etc/fstab" <<'FSTAB'
# PurpleOS filesystem table
LABEL=PURPLE_ROOT  /         ext4  defaults,errors=remount-ro  0 1
LABEL=PURPLE_EFI   /boot/efi vfat  umask=0077,nofail           0 1
tmpfs              /tmp      tmpfs defaults,nosuid,nodev       0 0
FSTAB
    fi

    # Create purple user (input group for keyboard access via evdev)
    # No password: this is an offline appliance for kids, not a multi-user system
    chroot "$MOUNT_DIR" useradd -m -s /bin/bash purple
    chroot "$MOUNT_DIR" usermod -aG sudo,input purple
    chroot "$MOUNT_DIR" passwd -l purple

    # Family rooms run as purple-room: no login, no home, no groups, no sudo (guides/family-rooms.md)
    chroot "$MOUNT_DIR" useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin purple-room

    # Install Purple Computer application
    log_info "Installing Purple Computer application..."

    # Setup apt sources for universe repository (needed for pip)
    cat > "$MOUNT_DIR/etc/apt/sources.list" <<SOURCES
deb $MIRROR $DIST $COMPONENTS
deb $MIRROR $DIST-updates $COMPONENTS
deb $SECURITY_SRC $COMPONENTS
SOURCES

    # Don't install Recommended packages. This is an appliance, not a desktop.
    # Saves ~100-200MB by skipping optional extras (e.g. bluetooth modules,
    # extra font packages, documentation). Test boot after changing this.
    echo 'APT::Install-Recommends "0";' > "$MOUNT_DIR/etc/apt/apt.conf.d/99norecommends"

    chroot "$MOUNT_DIR" apt-get update

    # Preseed console-setup so its postinst doesn't prompt (it's pulled in by kbd/casper).
    chroot "$MOUNT_DIR" bash -c 'echo "console-setup console-setup/charmap47 select UTF-8" | debconf-set-selections'
    chroot "$MOUNT_DIR" bash -c 'echo "console-setup console-setup/codeset47 select Guess optimal character set" | debconf-set-selections'

    # Install pip, SDL libraries for pygame, audio support, and X11/GUI stack (requires universe repository)
    # NOTE: We deliberately omit xserver-xorg-video-all to use the modesetting driver
    # built into xserver-xorg-core. This avoids xf86EnableIO errors from legacy drivers
    # (vesa, fbdev) trying to access VGA I/O ports under rootless X.
    # Mesa is required for glamor acceleration with modesetting.
    #
    # X11: minimal packages instead of the `xorg` metapackage (which pulls in
    # x11-apps, xfonts-base, xfonts-utils, x11-session-utils, xorg-docs, etc.)
    # All Recommends-only, so --no-install-recommends silently drops them:
    # linux-firmware (GPU firmware for display), firmware-sof-signed (Intel
    # SOF DSP firmware; without it DMIC laptops, most 2019+ Intel consumer
    # machines, probe NO sound card while Pulse's dummy sink hides the
    # failure), and the ALSA UCM/topology mixer profiles SOF cards need.
    # Legacy HDA machines never read these, so they can't regress.
    chroot "$MOUNT_DIR" apt-get install -y $FIRMWARE_PKGS $ARCH_PKGS \
        alsa-ucm-conf alsa-topology-conf

    chroot "$MOUNT_DIR" apt-get install -y \
        python3-pip \
        libsdl2-2.0-0 libsdl2-mixer-2.0-0 libsdl2-image-2.0-0 libsdl2-ttf-2.0-0 \
        alsa-utils pulseaudio pulseaudio-utils \
        flite \
        xinit x11-xserver-utils \
        xserver-xorg-core \
        xserver-xorg-input-libinput \
        xkb-data xauth \
        dbus libpam-systemd procps \
        libgl1-mesa-dri \
        matchbox-window-manager \
        picom \
        xterm \
        fontconfig \
        fonts-noto-color-emoji \
        xkbset \
        unclutter \
        zstd \
        pv \
        kbd \
        evtest \
        strace \
        smartmontools \
        parted e2fsprogs \
        $BOOT_TOOL_PKGS

    # usbutils: the Support info screens shell out to lsusb (USB speaker
    # guidance depends on seeing the device).
    chroot "$MOUNT_DIR" apt-get install -y usbutils

    # Printing: plug in a USB printer and Print appears (guides/printing.md).
    # ipp-usb covers driverless printers; the drivers cover the older tail.
    chroot "$MOUNT_DIR" apt-get install -y cups ipp-usb \
        printer-driver-hpcups printer-driver-gutenprint printer-driver-brlaser \
        printer-driver-escpr printer-driver-splix printer-driver-foo2zjs \
        printer-driver-c2esp printer-driver-pxljr

    # Verify everything the boot, install and X session shell out to actually
    # landed. With APT::Install-Recommends=0 a Recommends-only relationship
    # silently leaves tools absent, and Ubuntu's base set carries packages
    # implicitly that Debian's does not: the i386 image shipped without dbus
    # and libpam-systemd, so rootless X could never open the GPU. On Noble
    # `grub-install` ships in `grub2-common` (NOT `grub-common`, a transitional
    # package without it) and `grub-pc-bin` provides the i386-pc modules.
    log_info "Verifying runtime tooling is present in the golden image..."
    MISSING=""
    for cmd in $BOOT_TOOL_CMDS pv dbus-daemon pgrep startx xset xsetroot xrandr \
               xkbset unclutter matchbox-window-manager picom pactl paplay amixer \
               lsblk udevadm flite logger lp lpadmin lpinfo lpstat ipptool ipp-usb $UKI_CMDS; do
        chroot "$MOUNT_DIR" bash -c "command -v $cmd >/dev/null" || MISSING="$MISSING $cmd"
    done
    for path in $BOOT_TOOL_PATHS /usr/lib/systemd/system/dbus.socket "/usr/lib/*/security/pam_systemd.so" $UKI_PATHS; do
        chroot "$MOUNT_DIR" bash -c "compgen -G '$path' >/dev/null" || MISSING="$MISSING $path"
    done
    if [ -n "$MISSING" ]; then
        echo "ERROR: required runtime tooling missing from golden image:$MISSING"
        echo ""
        echo "--- installed packages that might be involved ---"
        chroot "$MOUNT_DIR" dpkg -l 2>/dev/null | grep -iE 'grub|efibootmgr|dbus|pam|procps|xserver|pulseaudio' || echo "(none)"
        exit 1
    fi
    log_info "  boot, X session and audio tooling all present"

    # If apt upgraded the kernel (noble-updates has newer versions), install
    # modules-extra for the new version too, then rebuild initrd.
    # (The Pi ships two kernels on purpose, one per board family.)
    KVER_NOW=$(ls -v "$MOUNT_DIR/lib/modules/" | tail -1)
    if [ "$BOOT" != pi ] && [ "$KVER_NOW" != "$KVER" ]; then
        log_info "Kernel upgraded: $KVER -> $KVER_NOW"
        [ "$MODULES_EXTRA" != 1 ] || chroot "$MOUNT_DIR" apt-get install -y "linux-modules-extra-$KVER_NOW"

        # Remove old kernel to save ~100-200MB (appliance only needs one kernel)
        log_info "Removing old kernel $KVER..."
        chroot "$MOUNT_DIR" apt-get remove --purge -y \
            "linux-image-$KVER" "linux-modules-$KVER" "linux-modules-extra-$KVER" 2>/dev/null || true

        KVER="$KVER_NOW"
    fi

    # Neuter casper-stop: its shutdown prompt ("remove media, press enter")
    # hangs when the USB is removed. We handle our own reboot UX in
    # parent_menu.py. Belt-and-suspenders with /run/casper-no-prompt.
    if [ -f "$MOUNT_DIR/usr/share/initramfs-tools/scripts/casper-premount/ORDER" ]; then
        log_info "Checking for casper-stop in initramfs scripts..."
    fi
    for f in "$MOUNT_DIR/usr/share/initramfs-tools/scripts/"*/casper-stop \
             "$MOUNT_DIR/usr/share/casper/casper-stop" \
             "$MOUNT_DIR/sbin/casper-stop" \
             "$MOUNT_DIR/etc/init.d/casper"; do
        if [ -f "$f" ]; then
            log_info "Neutering casper shutdown hook: $f"
            echo '#!/bin/sh' > "$f"
            echo 'exit 0' >> "$f"
        fi
    done

    # Keep the initrd lean: slow pre-kernel loaders read every byte of it on
    # every boot (Apple EFI SATA: ~0.5MB/s, so 44MB of dead weight is 90s).
    # Measured on the shipped initrd, the weight was .ko.zst modules for the
    # MODULES=most set plus their firmware (Mellanox switch, NetXen 10GbE...):
    # hardware classes the rootfs prune already removes, riding along in an
    # uncompressed early cpio. Three prunes, mirroring the rootfs prune:
    #   1. net-class modules (initrds never network-boot here)
    #   2. GPU modules (nouveau appears via MODULES=dep regens on machines;
    #      removing module+firmware together means no card ever probes
    #      firmware-less from the initrd; display init happens post-pivot,
    #      which purple-wait-display exists to absorb)
    #   3. any firmware file no remaining module references (firmware without
    #      its module is unloadable from the initrd by construction)
    # "zzz-" sorts last within /etc hooks; /etc hooks run after /usr/share
    # hooks (mkinitramfs runs the two dirs as separate passes).
    # See docs/plans/macbook5-slow-boot.md.
    cat > "$MOUNT_DIR/etc/initramfs-tools/hooks/zzz-purple-lean-initrd" <<'LEANINITRD'
#!/bin/sh
PREREQ=""
prereqs() { echo "$PREREQ"; }
case "$1" in prereqs) prereqs; exit 0 ;; esac

MODDIR="$DESTDIR/usr/lib/modules"
for d in kernel/drivers/net kernel/drivers/bluetooth kernel/net/bluetooth \
         kernel/net/wireless kernel/drivers/nfc kernel/drivers/isdn \
         kernel/drivers/gpu kernel/drivers/infiniband; do
    rm -rf "$MODDIR"/*/"$d"
done
rm -rf "$DESTDIR/usr/lib/firmware/nvidia"

KEEP=$(mktemp)
find "$MODDIR" -name '*.ko*' -print0 2>/dev/null \
    | xargs -0 -r modinfo -F firmware 2>/dev/null | sort -u > "$KEEP"
FWDIR="$DESTDIR/usr/lib/firmware"
if [ -d "$FWDIR" ]; then
    find "$FWDIR" -type f | while read -r f; do
        rel="${f#"$FWDIR"/}"; rel="${rel%.zst}"; rel="${rel%.xz}"
        grep -qxF "$rel" "$KEEP" || rm -f "$f"
    done
    find "$FWDIR" -xtype l -delete 2>/dev/null
    find "$FWDIR" -type d -empty -delete 2>/dev/null
fi
rm -f "$KEEP"

[ -n "$version" ] && [ -d "$MODDIR/$version" ] && \
    depmod -b "$DESTDIR" "$version" 2>/dev/null
exit 0
LEANINITRD
    chmod +x "$MOUNT_DIR/etc/initramfs-tools/hooks/zzz-purple-lean-initrd"

    # PURPLEINFO is exFAT so boot menus skip it; the initramfs stick report mounts it,
    # and unlike FAT, exfat is a module. The Pi card has no PURPLEINFO.
    [ "$BOOT" = pi ] || echo exfat >> "$MOUNT_DIR/etc/initramfs-tools/modules"
    # MODULES=most brings ufshcd-core but not the PCI host driver, so an installed
    # Purple on UFS storage (new budget laptops, e.g. HP 14 N150) never found its root.
    [ "$PURPLE_ARCH" != amd64 ] || echo ufshcd-pci >> "$MOUNT_DIR/etc/initramfs-tools/modules"

    # Rebuild initrd to include casper scripts (installed above, casper-stop neutered)
    KVERS="$KVER"
    [ "$BOOT" != pi ] || KVERS=$(ls "$MOUNT_DIR/lib/modules/")
    for kver in $KVERS; do
        chroot "$MOUNT_DIR" update-initramfs -u -k "$kver"
        verify_lean_initrd "$kver"
    done
    # A Cirrus codec module loaded from the initrd would bypass purple-mac-audio, which lives in the rootfs
    if [ "$PURPLE_ARCH" = amd64 ] && chroot "$MOUNT_DIR" lsinitramfs "/boot/initrd.img-$KVER" \
        | grep -qE 'snd-hda-codec-(cirrus|cs8409)'; then
        echo "ERROR: initrd.img-$KVER carries a Cirrus codec module; Mac speaker drivers would be skipped" >&2
        exit 1
    fi

    if [ "$PURPLE_ARCH" = "i386" ]; then
        # The Key's boot script (casper's stand-in) and its hook: the hook only
        # fires for the Key's initrd (PURPLE_KEY_INITRD=1), the script is inert otherwise.
        cp /purple-src/build-scripts/initramfs/purple-live-hook "$MOUNT_DIR/etc/initramfs-tools/hooks/purple-live"
        cp /purple-src/build-scripts/initramfs/purple-live "$MOUNT_DIR/etc/initramfs-tools/scripts/purple-live"
        chmod +x "$MOUNT_DIR/etc/initramfs-tools/hooks/purple-live"
    elif [ "$BOOT" = efi ]; then
        # dpkg's postinst builds the T2 initrd through the lean hook above
        install_pinned_deb "$T2_KERNEL_URL" "$T2_KERNEL_SHA256"
        install_pinned_deb "$T2_AUDIO_URL" "$T2_AUDIO_SHA256"
        T2_KVER=$(ls "$MOUNT_DIR/lib/modules/" | grep -- -t2)
        [ -f "$MOUNT_DIR/boot/initrd.img-$T2_KVER" ] || chroot "$MOUNT_DIR" update-initramfs -c -k "$T2_KVER"
        verify_lean_initrd "$T2_KVER"
        ln -sf "vmlinuz-$T2_KVER" "$MOUNT_DIR/boot/vmlinuz-t2"
        ln -sf "initrd.img-$T2_KVER" "$MOUNT_DIR/boot/initrd.img-t2"
        mkdir -p "$MOUNT_DIR/boot/grub"
        /purple-src/build-scripts/newkernel-gpus.sh "$MOUNT_DIR/lib/modules/$KVER/modules.alias" \
            "$MOUNT_DIR/lib/modules/$T2_KVER/modules.alias" > "$MOUNT_DIR/boot/grub/purple-newkernel-gpus.cfg"
        grep -q 46d3 "$MOUNT_DIR/boot/grub/purple-newkernel-gpus.cfg" \
            || { echo "ERROR: Intel N150 graphics missing from the newer-kernel chip list" >&2; exit 1; }
        log_info "T2 kernel: $T2_KVER"
    fi

    # Verify sound modules are present (fail the build if not)
    log_info "Kernel version: $KVER"
    if [ ! -d "$MOUNT_DIR/lib/modules/$KVER/$SOUND_MODULE_DIR" ]; then
        echo "ERROR: Sound modules not found! linux-modules-extra may have failed to install."
        ls -R "$MOUNT_DIR/lib/modules/$KVER/kernel/sound/" 2>/dev/null
        exit 1
    fi
    log_info "Sound modules verified"

    # UI fonts ship inside purplecomputer/fonts; Noto Color Emoji comes from apt above.
    # The parent-menu xterm resolves IBM Plex Mono from that bundled dir via
    # XDG_DATA_HOME (see rooms/parent_menu.py), so no system font install here.

    # Install fontconfig rule to prioritize Noto Color Emoji
    # Without this, some emoji render as monochrome outlines instead of color
    log_info "Installing emoji fontconfig rule..."
    cp /purple-src/config/fontconfig/99-emoji.conf "$MOUNT_DIR/etc/fonts/conf.d/"

    chroot "$MOUNT_DIR" fc-cache -fv

    # Copy application files (project root is mounted at /purple-src)
    mkdir -p "$MOUNT_DIR/opt/purple"
    # Create /var/log/purple at every boot via systemd-tmpfiles. A build-time
    # mkdir in the squashfs is hidden by casper's /var/log mount (tmpfs on
    # standard ISO, ext4 on debug ISO), so it has to happen at runtime AFTER
    # the mount -- which is exactly what systemd-tmpfiles-setup.service does.
    mkdir -p "$MOUNT_DIR/etc/tmpfiles.d"
    cat > "$MOUNT_DIR/etc/tmpfiles.d/purple.conf" <<'TMPFILES'
d /var/log/purple 0755 purple purple -
TMPFILES
    cp -r /purple-src/purplecomputer "$MOUNT_DIR/opt/purple/"
    cp -r /purple-src/packs "$MOUNT_DIR/opt/purple/"
    cp /purple-src/requirements.txt "$MOUNT_DIR/opt/purple/"
    cp /purple-src/scripts/debug-shell.sh "$MOUNT_DIR/opt/purple/"
    cp /purple-src/scripts/parent-shell-rc.sh "$MOUNT_DIR/opt/purple/"

    # Copy on-device scripts (everything in scripts/on-device/)
    # These are available on the image for debugging from the parent menu terminal
    if [ -d /purple-src/scripts/on-device ]; then
        mkdir -p "$MOUNT_DIR/opt/purple/scripts"
        cp /purple-src/scripts/on-device/*.py "$MOUNT_DIR/opt/purple/scripts/" 2>/dev/null || true
        cp /purple-src/scripts/on-device/*.sh "$MOUNT_DIR/opt/purple/scripts/" 2>/dev/null || true
        chmod +x "$MOUNT_DIR/opt/purple/scripts/log-performance.py"
        ln -sf /opt/purple/scripts/log-performance.py "$MOUNT_DIR/usr/local/bin/log-performance"
    fi

    # Install build deps for compiling Python C extensions + keyd + purple-reboot.
    # evdev needs gcc + linux/input.h. keyd needs gcc + make. All removed after.
    chroot "$MOUNT_DIR" apt-get install -y gcc make linux-libc-dev python3-dev

    # Install Python dependencies from requirements.txt
    # requirements.txt pins numpy<2 only on x86_64 (for old CPUs, guides/numpy-pin.md);
    # elsewhere numpy comes from apt (no 1.x wheels for i686 or trixie's Python 3.13)
    [ "$PURPLE_ARCH" = "amd64" ] || chroot "$MOUNT_DIR" apt-get install -y python3-numpy
    chroot "$MOUNT_DIR" $SETARCH pip3 install --no-cache-dir --break-system-packages -r /opt/purple/requirements.txt
    # Pi: py-spy samples Purple's Python stacks for `savelog profile` (idle unless run)
    [ "$BOOT" != pi ] || chroot "$MOUNT_DIR" pip3 install --no-cache-dir --break-system-packages py-spy

    # Precompile every .py into .pyc so boot doesn't pay cold-compile cost off
    # USB. Saves ~1-2s per cold boot on slow machines where bytecode generation
    # is noticeable. -f forces overwrite, -q stays quiet, -j 0 uses all cores.
    log_info "Precompiling Python bytecode..."
    chroot "$MOUNT_DIR" python3 -m compileall -f -q -j 0 /opt/purple/purplecomputer || true
    chroot "$MOUNT_DIR" python3 -m compileall -f -q -j 0 /usr/lib/python3 || true
    chroot "$MOUNT_DIR" python3 -m compileall -f -q -j 0 /usr/local/lib/python3 || true

    # Compile static reboot binary (used after install for USB-safe reboot).
    # Must happen before gcc is removed. Static linking = zero overlay dependency.
    mkdir -p "$MOUNT_DIR/opt/purple/bin"
    cp /purple-src/tools/purple-reboot.c "$MOUNT_DIR/tmp/purple-reboot.c"
    chroot "$MOUNT_DIR" gcc -static -o /opt/purple/bin/purple-reboot /tmp/purple-reboot.c
    rm -f "$MOUNT_DIR/tmp/purple-reboot.c"
    log_info "Compiled static reboot binary: $(stat -c %s "$MOUNT_DIR/opt/purple/bin/purple-reboot") bytes"
    # Static held-key check for the initramfs ("hold P while turning it on"),
    # copied into the casper initrd by 01-remaster-iso.sh.
    cp /purple-src/tools/purple-keyheld.c "$MOUNT_DIR/tmp/purple-keyheld.c"
    chroot "$MOUNT_DIR" gcc -static -O2 -o /opt/purple/bin/purple-keyheld /tmp/purple-keyheld.c
    rm -f "$MOUNT_DIR/tmp/purple-keyheld.c"

    # Build keyd from source. Ubuntu 24.04 noble doesn't package keyd (landed
    # in 24.10). keyd upstream ships only source tarballs, no prebuilt debs.
    # FORCE_SYSTEMD=1 is required because keyd's Makefile install target
    # gates the systemd unit install on `[ -e /run/systemd/system ]`, which
    # doesn't exist inside the build chroot. Without FORCE_SYSTEMD the unit
    # file would be silently skipped and the later systemctl enable would
    # fail. PREFIX=/usr puts the unit in /usr/lib/systemd/system/ (a path
    # systemd actually searches) rather than /usr/local/lib/systemd/system/.
    # See config/keyd/default.conf for why we need keyd.
    log_info "Building keyd from source..."
    KEYD_VERSION=2.6.0
    curl -fsSL "https://github.com/rvaiya/keyd/archive/refs/tags/v${KEYD_VERSION}.tar.gz" \
        -o "$MOUNT_DIR/tmp/keyd.tar.gz"
    chroot "$MOUNT_DIR" tar -xzf /tmp/keyd.tar.gz -C /tmp
    # Upstream allocates the pointer's size, not the struct's: 4 bytes short on i386.
    sed -i 's/calloc(1, sizeof vkbd)/calloc(1, sizeof *vkbd)/' "$MOUNT_DIR/tmp/keyd-${KEYD_VERSION}/src/vkbd/uinput.c"
    chroot "$MOUNT_DIR" bash -c "cd /tmp/keyd-${KEYD_VERSION} && make && make install PREFIX=/usr FORCE_SYSTEMD=1"
    rm -rf "$MOUNT_DIR/tmp/keyd.tar.gz" "$MOUNT_DIR/tmp/keyd-${KEYD_VERSION}"
    # Sanity-check the install BEFORE leaving this block. A silent failure
    # here (keyd built but unit file not installed, or binary missing) would
    # turn into a confusing "systemctl enable keyd.service" failure later,
    # or worse, a build that ships without keyd but with the config file.
    if [ ! -x "$MOUNT_DIR/usr/bin/keyd" ]; then
        echo "ERROR: /usr/bin/keyd missing after build" >&2
        exit 1
    fi
    if [ ! -f "$MOUNT_DIR/usr/lib/systemd/system/keyd.service" ]; then
        echo "ERROR: /usr/lib/systemd/system/keyd.service missing after make install (FORCE_SYSTEMD=1 did not take effect)" >&2
        exit 1
    fi
    log_info "keyd installed: $(chroot "$MOUNT_DIR" /usr/bin/keyd -v 2>&1 || echo 'keyd -v failed')"

    [ "$PURPLE_ARCH" != amd64 ] || install_mac_audio

    # Remove build deps (only needed for compilation).
    # --no-auto-remove prevents apt from cascading into unrelated packages.
    log_info "Packages apt will remove with build deps:"
    chroot "$MOUNT_DIR" apt-get remove --purge -y -s gcc make linux-libc-dev python3-dev 2>/dev/null | grep "^Remv" || true

    chroot "$MOUNT_DIR" apt-get remove --purge -y --no-auto-remove gcc make linux-libc-dev python3-dev 2>/dev/null || true

    # Download Piper TTS voice models. English is LibriTTS-R medium (American English, speaker 6006)
    # with its noise fixed, from R2 (scripts/voice_model.sh). Medium is ~4.5x faster than high on CPUs
    # without AVX (Celeron N3060/N4000). The i386 image has no onnxruntime, so it gets only the flite
    # voice below. The Spanish and Mandarin voices belong to packs/lang-es and packs/lang-zh.
    if [ "$PIPER" = 1 ]; then
        log_info "Downloading Piper TTS voice models..."
        VOICE_DIR="$MOUNT_DIR/opt/purple/piper-voices"
        source /purple-src/scripts/voice_model.sh
        fetch_en_voice "$VOICE_DIR"
        for VOICE_PATH in es/es_MX/ald/medium/es_MX-ald-medium zh/zh_CN/huayan/medium/zh_CN-huayan-medium; do
            for EXT in onnx onnx.json; do
                curl -fsSL "https://huggingface.co/rhasspy/piper-voices/resolve/main/${VOICE_PATH}.${EXT}" -o "$VOICE_DIR/$(basename "$VOICE_PATH").${EXT}"
            done
        done
    fi

    # The Quick voice (flite cmu_us_lnh). Festvox serves it over plain http only, so pin the hash.
    log_info "Downloading flite voice..."
    FLITE_VOICE_DIR="$MOUNT_DIR/opt/purple/flite-voices"
    mkdir -p "$FLITE_VOICE_DIR"
    curl -fsSL "http://festvox.org/flite/packed/flite-2.3/voices/cmu_us_lnh.flitevox" -o "$FLITE_VOICE_DIR/cmu_us_lnh.flitevox"
    echo "d3fb6b1c4f781fc5c9b1ea5efdc8c46c1ce5e74cf349cd78c1fae3c0e19d7c9f  $FLITE_VOICE_DIR/cmu_us_lnh.flitevox" | sha256sum -c --quiet -

    # Create launcher script
    # The launcher writes timestamped markers to the boot log before and
    # around the python exec so we can tell whether a hang is in the shell
    # launcher, the python interpreter startup, or purplecomputer's imports.
    cat > "$MOUNT_DIR/usr/local/bin/purple" <<'LAUNCHER'
#!/bin/bash
# Launches the Purple app (an SDL window on the X session xinitrc started).
# Nothing here is user-visible: the app paints its own screen, so stderr can
# stay on the xinitrc log where SDL and Python diagnostics belong.
cd /opt/purple

BOOT_LOG_TMP=/tmp/purple-boot.log
BOOT_LOG_PERSIST=/var/log/purple/boot.log
_log() {
    local msg="[$(date '+%H:%M:%S.%3N')] [launcher] $1"
    echo "$msg" >> "$BOOT_LOG_TMP" 2>/dev/null || true
    echo "$msg" >> "$BOOT_LOG_PERSIST" 2>/dev/null || true
    logger -t purple-boot -- "$msg" 2>/dev/null || true
}

_log "launcher entered pid=$$"

export PYTHONUNBUFFERED=1
export PYTHONFAULTHANDLER=1
export PYGAME_HIDE_SUPPORT_PROMPT=1

_log "exec python3 -m purplecomputer"
exec python3 -m purplecomputer "$@"
LAUNCHER
    chmod +x "$MOUNT_DIR/usr/local/bin/purple"
    # Parent Menu terminal: `check-room` lists the family rooms on this computer and says why one stopped
    printf '#!/bin/sh\nPYTHONPATH=/opt/purple exec python3 -m purplecomputer.roomkit.check "$@"\n' > "$MOUNT_DIR/usr/local/bin/check-room"
    chmod +x "$MOUNT_DIR/usr/local/bin/check-room"
    printf '#!/bin/sh\nPYTHONPATH=/opt/purple exec python3 -m purplecomputer.stay_awake "$@"\n' > "$MOUNT_DIR/usr/local/bin/stay-awake"
    chmod +x "$MOUNT_DIR/usr/local/bin/stay-awake"

    # Mask getty@tty1: the purple-x11 service owns tty1 directly (no login shell needed)
    chroot "$MOUNT_DIR" systemctl mask getty@tty1.service

    # Early boot splash: paint tty1 purple with "Starting up..." message.
    # With console=tty2, tty1 is blank until agetty starts. This fills the gap.
    cat > "$MOUNT_DIR/usr/local/bin/purple-splash" <<'SPLASH'
#!/bin/sh
# In debug mode, enable SysRq (Alt+PrtSc+R to ungrab keyboard, then Ctrl+Alt+F2
# for a debug shell) and verbose logging, then skip the splash.
if [ -f /opt/purple/debug ]; then
    sysctl -w kernel.sysrq=1 kernel.printk="7 4 1 7" >/dev/null 2>&1
    exit 0
fi
# Silence kernel console messages (camera drivers, etc.) so they don't
# overwrite our splash. Works regardless of which modules are loaded.
dmesg -n 1 2>/dev/null
# Redefine VT color 0 (black) to Purple Computer purple (#2d1b4e),
# then clear screen (fills with purple) and show white text.
printf '\033]P02d1b4e\033[H\033[2J' > /dev/tty1 2>/dev/null
# Shutdown (ExecStop) repaints plain purple: "Starting up..." there reads as a restart
[ "$1" = stop ] || printf '\033[97m\033[5;7H Welcome to Purple Computer!\033[7;7H Starting up...\033[0m' > /dev/tty1 2>/dev/null
SPLASH
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-splash"

    cat > "$MOUNT_DIR/usr/local/bin/back" <<'BACK'
#!/bin/bash
exec sudo chvt 1
BACK
    chmod +x "$MOUNT_DIR/usr/local/bin/back"

    # dump-purple: send SIGUSR1 to the running purple python process so
    # boot_log's faulthandler dumps every thread's stack to the boot log.
    # Use from tty2 when python looks hung: `dump-purple` then tail the log.
    cat > "$MOUNT_DIR/usr/local/bin/dump-purple" <<'DUMP'
#!/bin/bash
set -e
pid=$(pgrep -f 'python.* -m purplecomputer' | head -1)
if [ -z "$pid" ]; then
    echo "no purplecomputer process found" >&2
    exit 1
fi
echo "dumping threads for pid=$pid"
sudo kill -USR1 "$pid"
echo "dump written to /var/log/purple/boot.log (and /tmp/purple-boot.log)"
echo "--- tail ---"
sleep 0.2
sudo tail -40 /var/log/purple/boot.log 2>/dev/null || sudo tail -40 /tmp/purple-boot.log
DUMP
    chmod +x "$MOUNT_DIR/usr/local/bin/dump-purple"

    # Shrink reported size on any fbcon tty (tty2, recovery shell, rescue)
    # so shell output stays inside the visible framebuffer area. Mac Retina
    # panels clip the bottom of the fb console.
    cat > "$MOUNT_DIR/etc/profile.d/purple-tty2.sh" <<'TTYFB'
case "$(tty)" in
    /dev/tty[0-9]*)
        rows=$(tput lines 2>/dev/null || echo 30)
        cols=$(tput cols 2>/dev/null || echo 80)
        stty rows $(( rows * 4 / 5 )) cols "$cols" 2>/dev/null || true
        ;;
esac
TTYFB

    cat > "$MOUNT_DIR/etc/systemd/system/purple-splash.service" <<'SPLASHUNIT'
[Unit]
Description=Purple Computer Boot Splash
DefaultDependencies=no
After=systemd-vconsole-setup.service
Before=getty@tty1.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/purple-splash
# On shutdown, repaint tty1 purple so no X.Org or systemd messages are visible
ExecStop=/usr/local/bin/purple-splash stop
RemainAfterExit=yes

[Install]
WantedBy=sysinit.target
SPLASHUNIT
    chroot "$MOUNT_DIR" systemctl enable purple-splash.service

    # Configure systemd-logind for power management
    # Purple handles power button and lid close with kid-friendly UX:
    #   Power tap = sleep screen, power hold 3s = shutdown, lid close = shutdown after 2 min
    # logind is set to ignore so Purple has full control.
    # If Purple isn't running, idle shutdown (30 min) and hardware power-off (10s hold) still work.
    mkdir -p "$MOUNT_DIR/etc/systemd/logind.conf.d"
    cat > "$MOUNT_DIR/etc/systemd/logind.conf.d/purple-power.conf" <<'LOGIND'
# Purple Computer power management
# Purple handles all power UX. logind ignores buttons so Purple has full control.
# Hardware 10-second power hold always works as emergency off (ACPI).
[Login]
# Power button: Purple handles tap (sleep) and hold (shutdown)
HandlePowerKey=ignore
HandlePowerKeyLongPress=ignore
# Lid: Purple handles it (immediate sleep face, shutdown after 10 min)
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
# No suspend/hibernate: on/off only for reliability across old laptops
HandleSuspendKey=ignore
HandleHibernateKey=ignore
# Allow purple user to shut down without password
PolicyKitBypassUsers=purple
LOGIND

    # Passwordless sudo: offline appliance, no security boundary needed
    cat > "$MOUNT_DIR/etc/sudoers.d/purple-nopasswd" <<'SUDOERS'
purple ALL=(ALL) NOPASSWD: ALL
SUDOERS
    chmod 440 "$MOUNT_DIR/etc/sudoers.d/purple-nopasswd"

    # purple may start exactly the sealed room launcher, with no arguments (purplecomputer/rooms/family_room.py)
    install -m 755 /purple-src/scripts/purple-room-run.sh "$MOUNT_DIR/usr/local/bin/purple-room-run"
    cat > "$MOUNT_DIR/etc/sudoers.d/purple-room" <<'SUDOERS'
purple ALL=(root) NOPASSWD: /usr/local/bin/purple-room-run ""
SUDOERS
    chmod 440 "$MOUNT_DIR/etc/sudoers.d/purple-room"
    # A broken sudoers file would break every sudo, shutdown included: fail the build instead
    chroot "$MOUNT_DIR" visudo -cf /etc/sudoers.d/purple-room

    # Disable SysRq magic keys (Alt+PrintScreen combos can force reboot, kill processes, etc.)
    # Kids mashing keys could accidentally trigger these. Value 0 = completely disabled.
    # Parents/admins can still use the power button for shutdown.
    mkdir -p "$MOUNT_DIR/etc/sysctl.d"
    cat > "$MOUNT_DIR/etc/sysctl.d/99-purple-sysrq.conf" <<'SYSCTL'
# Purple Computer: disable SysRq magic keys for kid-proofing
# Alt+SysRq+B = instant reboot, Alt+SysRq+O = instant poweroff, etc.
# These are dangerous when kids mash random key combinations.
kernel.sysrq = 0

# Suppress kernel messages on console (camera drivers, etc. leak to tty1 during boot).
# Format: console_loglevel default_message_loglevel minimum_console_loglevel default_console_loglevel
# Level 1 = only KERN_ALERT and KERN_EMERG reach the console.
kernel.printk = 1 1 1 1

# Allow unprivileged dmesg so the Support/diagnostics panel can show kernel audio
# messages without sudo. Ubuntu defaults this to 1 (restricted).
kernel.dmesg_restrict = 0
SYSCTL

    # Reduce systemd's default stop timeout from 90s to 15s.
    # If any service hangs during shutdown, the system won't wait 90s on a
    # purple screen. 15s is plenty for clean shutdown of all Purple services.
    mkdir -p "$MOUNT_DIR/etc/systemd/system.conf.d"
    cat > "$MOUNT_DIR/etc/systemd/system.conf.d/purple-timeouts.conf" <<'TIMEOUTS'
[Manager]
DefaultTimeoutStopSec=15s
TIMEOUTS

    # Disable Ctrl+Alt+Del reboot (systemd target)
    # By default this triggers a system reboot, which kids could hit accidentally
    chroot "$MOUNT_DIR" systemctl mask ctrl-alt-del.target

    # Suppress Ubuntu MOTD on login (PAM's pam_motd.so prints it even with --noissue)
    touch "$MOUNT_DIR/home/purple/.hushlogin"
    chown 1000:1000 "$MOUNT_DIR/home/purple/.hushlogin"

    # Pre-create .Xauthority so startx doesn't warn about it missing
    touch "$MOUNT_DIR/home/purple/.Xauthority"
    chown 1000:1000 "$MOUNT_DIR/home/purple/.Xauthority"

    # Copy xinitrc from project config (shared with dev environment)
    cp /purple-src/config/xinit/xinitrc "$MOUNT_DIR/home/purple/.xinitrc"
    chmod +x "$MOUNT_DIR/home/purple/.xinitrc"
    chown 1000:1000 "$MOUNT_DIR/home/purple/.xinitrc"

    # Copy X.Org configs
    mkdir -p "$MOUNT_DIR/usr/share/X11/xorg.conf.d"
    # Forces modesetting driver, avoids I/O port issues
    cp /purple-src/config/xorg/10-modesetting.conf "$MOUNT_DIR/usr/share/X11/xorg.conf.d/"
    # The 32-bit machines' GPUs (Intel 915/945: Atom netbooks, Core Duo) report 64
    # shader instructions; glamor needs 128 and modesetting treats that as fatal at
    # ScreenInit ("AddScreen/ScreenInit failed"). Kept on amd64: picom's glx vsync
    # path (guides/intel-display-tuning.md) rides on glamor's DRI3.
    [ "$GLAMOR" = 1 ] || sed -i '/Driver     "modesetting"/a\    Option     "AccelMethod" "none"' \
        "$MOUNT_DIR/usr/share/X11/xorg.conf.d/10-modesetting.conf"
    # Disable mouse/trackpad - kids use keyboard only
    cp /purple-src/config/xorg/40-disable-pointer.conf "$MOUNT_DIR/usr/share/X11/xorg.conf.d/"
    cp /purple-src/config/xorg/99-v3d.conf "$MOUNT_DIR/usr/share/X11/xorg.conf.d/"

    # Purple X11 service: systemd-managed, waits for GPU readiness before starting X
    cp /purple-src/config/systemd/purple-x11.service "$MOUNT_DIR/etc/systemd/system/"
    cp /purple-src/config/systemd/purple-x11-failed.service "$MOUNT_DIR/etc/systemd/system/"
    cp /purple-src/scripts/purple-wait-display.sh "$MOUNT_DIR/usr/local/bin/purple-wait-display"
    cp /purple-src/scripts/purple-backlight-max.sh "$MOUNT_DIR/usr/local/bin/purple-backlight-max"
    cp /purple-src/scripts/purple-admin-boot.sh "$MOUNT_DIR/usr/local/bin/purple-admin-boot"
    cp /purple-src/scripts/purple-x11-failed.sh "$MOUNT_DIR/usr/local/bin/purple-x11-failed"
    cp /purple-src/scripts/purple-start-compositor.sh "$MOUNT_DIR/usr/local/bin/purple-start-compositor"
    cp /purple-src/scripts/purple-boot-timing.sh "$MOUNT_DIR/usr/local/bin/purple-boot-timing"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-boot-timing"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-wait-display"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-backlight-max"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-admin-boot"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-x11-failed"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-start-compositor"
    # Tear-free compositor config (modesetting has no TearFree option of its own)
    mkdir -p "$MOUNT_DIR/etc/purple"
    cp /purple-src/config/picom/picom.conf "$MOUNT_DIR/etc/purple/picom.conf"
    chroot "$MOUNT_DIR" systemctl enable purple-x11.service

    # Persistent journald on installed systems (no-op on live, where the
    # overlay is tmpfs anyway). Enables `journalctl -b -1` for cross-reboot
    # post-mortems of Pulse/keyd/systemd failures. Size-capped so it can't
    # eat the SSD on long-running kid machines.
    # Not on the Pi: its root is a RAM overlay, so a persistent journal would only eat RAM
    [ "$BOOT" = pi ] || mkdir -p "$MOUNT_DIR/var/log/journal"
    mkdir -p "$MOUNT_DIR/etc/systemd/journald.conf.d"
    cat > "$MOUNT_DIR/etc/systemd/journald.conf.d/purple.conf" <<'JOURNAL'
# Purple Computer journald caps. See guides/audio-pipeline.md and the
# "holistic journald" discussion for rationale.
[Journal]
SystemMaxUse=100M
SystemKeepFree=500M
MaxRetentionSec=4week
JOURNAL

    # Post-boot audio diagnostic dump: writes a snapshot to
    # /var/log/purple/audio-*.log 12s after purple-x11 starts so broken-boot
    # audio failures can be post-mortemed from the installed system without
    # live shells. Read-only; uses `pactl --no-autospawn` and does not touch
    # any audio state.
    cp /purple-src/scripts/purple-audio-dump.sh "$MOUNT_DIR/usr/local/bin/purple-audio-dump"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-audio-dump"
    cp /purple-src/config/systemd/purple-audio-dump.service "$MOUNT_DIR/etc/systemd/system/"
    chroot "$MOUNT_DIR" systemctl enable purple-audio-dump.service
    # Boot report on the stick: purple-stick-log writes purple-diag-collect's
    # report and the live kernel log in place into PURPLE-LOG on the
    # PURPLEINFO partition, so a hung boot can be diagnosed from the stick
    # alone. Live boots only (condition in the unit). guides/boot-hang-debugging.md
    cp /purple-src/scripts/purple-diag-collect.sh "$MOUNT_DIR/usr/local/bin/purple-diag-collect"
    cp /purple-src/scripts/purple-stick-log.py "$MOUNT_DIR/usr/local/bin/purple-stick-log"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-diag-collect" "$MOUNT_DIR/usr/local/bin/purple-stick-log"
    cp /purple-src/config/systemd/purple-stick-log.service "$MOUNT_DIR/etc/systemd/system/"
    printf '#!/bin/sh\nsudo /usr/local/bin/purple-key-save --reset || exit 1\nexec sudo /usr/local/bin/purple-stick-log --reset\n' > "$MOUNT_DIR/usr/local/bin/cleanlog"
    chmod +x "$MOUNT_DIR/usr/local/bin/cleanlog"
    # Pi: `savelog` copies that report to the boot partition, which any computer can read
    [ "$BOOT" != pi ] || install -m 755 /purple-src/scripts/purple-savelog.sh "$MOUNT_DIR/usr/local/bin/savelog"
    chroot "$MOUNT_DIR" systemctl enable purple-stick-log.service
    # PURPLE-SAVE, beside PURPLE-LOG: what kids made comes back on the next
    # live boot (purple-key-save --restore; Purple runs --write). It loads
    # purple-stick-log's helpers from beside it in /usr/local/bin.
    install -m 755 /purple-src/scripts/purple-key-save.py "$MOUNT_DIR/usr/local/bin/purple-key-save"
    cp /purple-src/config/systemd/purple-key-save.service "$MOUNT_DIR/etc/systemd/system/"
    chroot "$MOUNT_DIR" systemctl enable purple-key-save.service
    cp /purple-src/scripts/purple-stage-reboot.sh "$MOUNT_DIR/usr/local/bin/purple-stage-reboot"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-stage-reboot"
    cp /purple-src/config/systemd/purple-stage-reboot.service "$MOUNT_DIR/etc/systemd/system/"
    chroot "$MOUNT_DIR" systemctl enable purple-stage-reboot.service
    install -m 755 /purple-src/scripts/purple-surface-keyboard.sh "$MOUNT_DIR/usr/local/bin/purple-surface-keyboard"
    cp /purple-src/config/systemd/purple-surface-keyboard.service "$MOUNT_DIR/etc/systemd/system/"
    chroot "$MOUNT_DIR" systemctl enable purple-surface-keyboard.service
    cp /purple-src/scripts/purple-usb-cache.py "$MOUNT_DIR/usr/local/bin/purple-usb-cache"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-usb-cache"
    cp /purple-src/config/systemd/purple-usb-cache.service "$MOUNT_DIR/etc/systemd/system/"
    chroot "$MOUNT_DIR" systemctl enable purple-usb-cache.service
    # Printing: nothing runs until a printer is plugged in. CUPS starts on its
    # socket, ipp-usb from its own udev rule, and avahi never (mDNS would talk
    # to a network; ipp-usb.conf turns its DNS-SD off).
    install -m 755 /purple-src/scripts/purple-printer-setup.sh "$MOUNT_DIR/usr/local/bin/purple-printer-setup"
    install -m 755 /purple-src/scripts/purple-printer-test.sh "$MOUNT_DIR/usr/local/bin/printer-test"
    # CUPS reaches USB printers itself; keep the kernel's usblp from claiming one first.
    echo "blacklist usblp" > "$MOUNT_DIR/etc/modprobe.d/purple-printing.conf"
    cp /purple-src/config/systemd/purple-printer.service "$MOUNT_DIR/etc/systemd/system/"
    cp /purple-src/config/udev/70-purple-printer.rules "$MOUNT_DIR/etc/udev/rules.d/"
    cp /purple-src/config/ipp-usb/ipp-usb.conf "$MOUNT_DIR/etc/ipp-usb/ipp-usb.conf"
    chroot "$MOUNT_DIR" systemctl disable cups.service cups.path || true
    chroot "$MOUNT_DIR" systemctl enable cups.socket
    chroot "$MOUNT_DIR" systemctl mask avahi-daemon.service avahi-daemon.socket
    # Hands-on loudness probe, run by a person from the parent-menu terminal.
    cp /purple-src/scripts/purple-audio-probe.sh "$MOUNT_DIR/usr/local/bin/purple-audio-probe"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-audio-probe"
    # Speech speed probe: CPU SIMD flags, clock, worker state, per-stage synthesis timings.
    cp /purple-src/scripts/purple-speech-probe.py "$MOUNT_DIR/usr/local/bin/purple-speech-probe"
    chmod +x "$MOUNT_DIR/usr/local/bin/purple-speech-probe"

    # Family packs from any USB drive, the Purple Key included: udev starts
    # the templated unit, which mounts the drive read-only and runs
    # purplecomputer.usb_updater when it has packs on it. See
    # studio/PACK_FORMAT.md, "Where packs live".
    mkdir -p "$MOUNT_DIR/etc/udev/rules.d"
    cp /purple-src/config/udev/99-purple-update.rules "$MOUNT_DIR/etc/udev/rules.d/"
    cp /purple-src/config/systemd/purple-usb-update@.service "$MOUNT_DIR/etc/systemd/system/"

    # PulseAudio: enable per-user socket activation so Pulse comes up when the
    # purple user's logind session starts (purple-x11.service uses PAMName=login).
    # Without this, pygame/SDL (set to SDL_AUDIODRIVER=pulseaudio via the service
    # Environment=) can't find a Pulse server and audio falls through to "not
    # working" even on machines where audio would otherwise be fine.
    # Disable BOTH systemd-managed Pulse units so startup is handled purely
    # by libpulse's client-side autospawn (the Ubuntu-supported happy path).
    # Why not socket activation: stock /etc/pulse/default.pa loads
    # module-native-protocol-unix unconditionally, which tries to create the
    # socket file /run/user/1000/pulse/native. If pulseaudio.socket already
    # bound that path, Pulse's module init fails with EADDRINUSE, Pulse
    # exits, the pid file is left, systemd retries forever. Autospawn
    # avoids the collision entirely: no Pulse until a client connects, at
    # which point Pulse owns the socket cleanly.
    # Use `rm -f` rather than `systemctl disable` because the latter
    # propagates via [Install] Also= and removes the wrong things.
    rm -f "$MOUNT_DIR/etc/systemd/user/sockets.target.wants/pulseaudio.socket"
    rm -f "$MOUNT_DIR/etc/systemd/user/default.target.wants/pulseaudio.service"

    # Ubuntu's stock /etc/pulse/default.pa already loads module-switch-on-connect,
    # so no drop-in is needed for USB hotplug to follow to the new sink. A
    # previous iteration dropped a second load-module line into default.pa.d/,
    # which caused Pulse to abort on startup with "Module should be loaded once
    # at most. Refusing to load" and wedged audio entirely.

    # Verify the audio pipeline is installed and configured correctly.
    # Mirrors the grub-install / efibootmgr verification pattern above.
    log_info "Verifying audio pipeline is configured..."
    AUDIO_MISSING=""
    chroot "$MOUNT_DIR" bash -c "command -v pulseaudio >/dev/null" || AUDIO_MISSING="$AUDIO_MISSING pulseaudio"
    # pactl is the runtime volume backend (purplecomputer/audio.py); without it
    # volume silently falls back to amixer's linear-raw scale.
    chroot "$MOUNT_DIR" bash -c "command -v pactl >/dev/null" || AUDIO_MISSING="$AUDIO_MISSING pulseaudio-utils"
    # Guard against the duplicate-load footgun ever coming back.
    if [ -f "$MOUNT_DIR/etc/pulse/default.pa.d/10-purple.pa" ]; then
        AUDIO_MISSING="$AUDIO_MISSING stale-10-purple.pa-dropin-present"
    fi
    # Guard against socket-activation footguns: NEITHER the socket nor the
    # service may be enabled. Pulse must come up via client-side autospawn
    # only, otherwise module-native-protocol-unix fights the systemd-bound
    # socket at /run/user/1000/pulse/native and crash-loops.
    if [ -L "$MOUNT_DIR/etc/systemd/user/sockets.target.wants/pulseaudio.socket" ]; then
        AUDIO_MISSING="$AUDIO_MISSING pulseaudio.socket-still-enabled"
    fi
    if [ -L "$MOUNT_DIR/etc/systemd/user/default.target.wants/pulseaudio.service" ]; then
        AUDIO_MISSING="$AUDIO_MISSING pulseaudio.service-still-enabled"
    fi
    # UCM profiles: SOF cards need them for usable mixer paths; Recommends
    # only, so a package-list edit can silently drop them. (intel/sof itself
    # is guarded post-prune, where it could also vanish.)
    [ -d "$MOUNT_DIR/usr/share/alsa/ucm2" ] || AUDIO_MISSING="$AUDIO_MISSING alsa-ucm-conf"
    if [ -n "$AUDIO_MISSING" ]; then
        echo "ERROR: audio pipeline incomplete in golden image:$AUDIO_MISSING"
        exit 1
    fi
    log_info "  pulseaudio + pactl installed; autospawn-only (no systemd enable); stock default.pa handles switch-on-connect; UCM present"

    # keyd: kernel keymap daemon. See config/keyd/default.conf for rationale.
    mkdir -p "$MOUNT_DIR/etc/keyd"
    cp /purple-src/config/keyd/default.conf "$MOUNT_DIR/etc/keyd/default.conf"
    chroot "$MOUNT_DIR" systemctl enable keyd.service

    mkdir -p "$MOUNT_DIR/etc/purple"

    # Store canonical copies of dotfiles in /etc/purple/ (casper can't shadow these).
    # The casper live boot hook copies them back to /home/purple/ after casper's
    # adduser overwrites the home directory with skeleton files.
    cp /purple-src/config/xinit/xinitrc "$MOUNT_DIR/etc/purple/xinitrc"

    # Stamp build version so parents can report it from the Parent Menu.
    # PURPLE_VERSION env var is set by build-in-docker.sh.
    # Falls back to git short hash + build date. /etc/purple-commit always
    # carries the source commit so the ship scripts can match an ISO to
    # the checkout even when a friendly version hides the hash.
    local git_hash="${PURPLE_COMMIT:-}"
    if [ -z "$git_hash" ]; then
        git_hash=$(git -C /purple-src rev-parse --short HEAD 2>/dev/null || echo "unknown")
    fi
    local build_version="${PURPLE_VERSION:-build-${git_hash}-$(date +%Y%m%d)}"
    echo "$build_version" > "$MOUNT_DIR/etc/purple-version"
    echo "$git_hash" > "$MOUNT_DIR/etc/purple-commit"
    log_info "Version stamp: $build_version (commit $git_hash)"

    # tty2: autologin as purple, starts at sysinit.target (not getty.target).
    # This gives us a debug shell even when something blocks multi-user.target.
    mkdir -p "$MOUNT_DIR/etc/systemd/system/getty@tty2.service.d"
    cat > "$MOUNT_DIR/etc/systemd/system/getty@tty2.service.d/autologin.conf" <<'AUTOLOGIN'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin purple --skip-login --noclear --noissue --nohostname %I $TERM
AUTOLOGIN
    mkdir -p "$MOUNT_DIR/etc/systemd/system/sysinit.target.wants"
    ln -sf /lib/systemd/system/getty@.service "$MOUNT_DIR/etc/systemd/system/sysinit.target.wants/getty@tty2.service"

    if [ "$BOOT" = pi ]; then
        setup_pi_boot
    else
        setup_efi_boot
    fi

    # =========================================================================
    # SIZE REDUCTION: strip everything not needed for an offline kids' appliance
    # These changes apply to both the squashfs AND the golden image (2x savings).
    # This block runs LAST, after all apt operations (including boot chain setup).
    # =========================================================================

    # Remove pip (no longer needed after installing requirements)
    # Use --no-auto-remove to prevent apt from cascading into kernel packages.
    log_info "Removing pip and build tools..."
    chroot "$MOUNT_DIR" pip3 cache purge 2>/dev/null || true

    # Log what apt plans to remove (for debugging disappearing packages)
    log_info "Packages apt will remove with python3-pip:"
    chroot "$MOUNT_DIR" apt-get remove --purge -y -s python3-pip 2>/dev/null | grep "^Remv" || true

    chroot "$MOUNT_DIR" apt-get remove --purge -y --no-auto-remove python3-pip 2>/dev/null || true

    chroot "$MOUNT_DIR" apt-get clean

    # Remove apt package lists (~30-50MB, not needed on appliance)
    rm -rf "$MOUNT_DIR/var/lib/apt/lists/"*

    # Strip documentation, man pages, and lintian data (~50-80MB)
    rm -rf "$MOUNT_DIR/usr/share/doc"
    rm -rf "$MOUNT_DIR/usr/share/man"
    rm -rf "$MOUNT_DIR/usr/share/info"
    rm -rf "$MOUNT_DIR/usr/share/lintian"

    # The Pi installs no firmware packages (its GPU and audio need none)
    [ "$BOOT" = pi ] || prune_firmware

    # Remove networking kernel modules only. This is an offline appliance:
    # no WiFi, no Bluetooth, no ethernet.
    # We intentionally keep all other modules (GPU, sound, media, platform, etc.)
    # because they have hidden dependency chains that break on specific hardware
    # if removed (e.g., i915 depends on drivers/media/cec via drm_display_helper).
    log_info "Removing network kernel modules..."
    for kdir in "$MOUNT_DIR/lib/modules"/*/kernel; do
        rm -rf "$kdir/drivers/net"           # All network drivers (WiFi, ethernet, USB net)
        rm -rf "$kdir/drivers/bluetooth"     # Bluetooth drivers
        rm -rf "$kdir/net/bluetooth"         # Bluetooth protocol stack
        rm -rf "$kdir/net/wireless"          # Wireless stack (cfg80211, mac80211)
        rm -rf "$kdir/drivers/nfc"           # NFC/RFID
        rm -rf "$kdir/drivers/isdn"          # Legacy telecom
    done

    # Rebuild module dependency databases after pruning, then verify critical
    # modules can load with all their dependencies: modprobe --dry-run resolves
    # the full chain and fails if any required module was removed above.
    log_info "Verifying critical kernel modules..."
    MODULES_FAILED=0
    for kver in $(ls "$MOUNT_DIR/lib/modules/"); do
        chroot "$MOUNT_DIR" depmod -a "$kver"
        for mod in $MODULE_CHECKS; do
            if chroot "$MOUNT_DIR" modprobe -S "$kver" --dry-run "$mod" 2>/dev/null; then
                log_info "  $kver $mod: OK"
            else
                echo "ERROR: modprobe --dry-run $mod failed for $kver! A dependency was likely removed."
                echo "  Run: modprobe -v $mod  to see which module is missing."
                MODULES_FAILED=1
            fi
        done
    done
    if [ "$MODULES_FAILED" -eq 1 ]; then
        exit 1
    fi

    # Unmount virtual filesystems BEFORE creating squashfs
    # Otherwise mksquashfs tries to include /proc, /sys, /dev (huge and slow)
    log_info "Unmounting virtual filesystems..."
    sync
    umount "$MOUNT_DIR/dev/pts" 2>/dev/null || true
    umount "$MOUNT_DIR/dev" 2>/dev/null || true
    umount "$MOUNT_DIR/sys" 2>/dev/null || true
    umount "$MOUNT_DIR/proc" 2>/dev/null || true

    # Ensure empty mountpoint directories exist (kernel needs them at boot).
    # mksquashfs -e excludes entire directory trees, so we exclude contents
    # via -wildcards instead, preserving the empty directories.
    mkdir -p "$MOUNT_DIR/dev" "$MOUNT_DIR/proc" "$MOUNT_DIR/sys"

    if [ "$PURPLE_ARCH" = "i386" ]; then
        # The 32-bit Key has no casper: this kernel and initrd boot the squashfs
        # below as a live session (or install the image directly on low RAM).
        log_info "Building the Key's initrd..."
        chroot "$MOUNT_DIR" env PURPLE_KEY_INITRD=1 mkinitramfs -o /tmp/initrd "$KVER"
        mv "$MOUNT_DIR/tmp/initrd" "$BUILD_DIR/initrd"
        cp -L "$MOUNT_DIR/boot/vmlinuz" "$BUILD_DIR/vmlinuz"
        log_info "  Key initrd: $(du -h "$BUILD_DIR/initrd" | cut -f1)"
    fi

    if [ "$BOOT" = pi ]; then
        populate_pi_data
    else
        build_live_squashfs
    fi


    # Zero freed blocks. Every purge above (linux-firmware, gcc, pip caches)
    # leaves its bytes in unallocated blocks, and zstd compresses that garbage
    # faithfully: 2.8GB of a 3.7GB image. See docs/plans/hardware-coverage.md.
    log_info "Zeroing free space..."
    dd if=/dev/zero of="$MOUNT_DIR/.zero-fill" bs=1M status=none 2>/dev/null || true
    sync
    rm -f "$MOUNT_DIR/.zero-fill"

    # Unmount and detach (the EXIT trap also calls cleanup_build as a safety net)

    log_info "Cleaning up mounts..."
    cleanup_build

    if [ "$BOOT" = pi ]; then
        publish_pi_image
        return
    fi

    # Compress golden image. Must stay a single zstd frame (no pzstd or other
    # multi-frame tools): install.sh's merge fallback detects a truncated
    # stream only because zstd errors on an unterminated frame; a truncation
    # landing on a frame boundary would decompress cleanly as a partial image.
    log_info "Compressing golden image..."
    # Via .part so a stopped build never leaves a truncated image beside the old .commit
    zstd -${ZSTD_LEVEL} -T0 -f "$GOLDEN_IMAGE" -o "$GOLDEN_COMPRESSED.part"

    # Stamp the exact decompressed byte size so install.sh can feed pv an
    # accurate total (zstd -l output columns aren't a reliable byte count).
    stat -c%s "$GOLDEN_IMAGE" > "${GOLDEN_COMPRESSED}.size"
    echo "$git_hash" > "${GOLDEN_COMPRESSED}.commit"
    mv -f "$GOLDEN_COMPRESSED.part" "$GOLDEN_COMPRESSED"

    log_info "✓ Golden image ready: $GOLDEN_COMPRESSED"
    log_info "  Original size: $(du -h $GOLDEN_IMAGE | cut -f1)"
    log_info "  Compressed: $(du -h $GOLDEN_COMPRESSED | cut -f1)"

    # Delete uncompressed image to save space
    rm -f "$GOLDEN_IMAGE"
}

main "$@"
