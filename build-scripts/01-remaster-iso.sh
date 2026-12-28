#!/usr/bin/env bash
# Remaster Ubuntu Server ISO for Purple Computer
#
# ARCHITECTURE: Live Boot + Install Payload
# - Download official Ubuntu Server 24.04 ISO
# - Replace squashfs with Purple Computer root filesystem
# - Modify initramfs (boot splash, dotfile restore, debug mode)
# - Add golden image payload (for install-to-disk via parent menu)
# - Update GRUB config
# - Rebuild ISO (normal + debug)

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/config.sh"
WORK_DIR="${BUILD_DIR}/remaster"
GOLDEN_IMAGE="${BUILD_DIR}/purple-os.img.zst"

UBUNTU_ISO="${BUILD_DIR}/${UBUNTU_ISO_NAME}"

GREEN='\033[0;32m'
BLUE='\033[0;34m'
NC='\033[0m'

log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_step() { echo -e "${BLUE}[STEP]${NC} $1"; }

# Fast build: use minimal compression for faster iteration
if [ "${FAST_BUILD:-0}" = "1" ]; then
    ZSTD_LEVEL=1
    log_info "FAST BUILD: using minimal compression"
else
    ZSTD_LEVEL=19
fi

create_live_boot_hook() {
    local HOOK_DIR="$1"

    # Create the live boot hook for casper-bottom.
    # Runs AFTER casper mounts the live root and /run is set up.
    # Restores dotfiles, sets up debug mode, and shows boot splash.
    cat > "$HOOK_DIR/80_purple_installer" << 'HOOK_EOF'
#!/bin/sh
# Purple Computer Live Boot Hook (casper-bottom)
#
# Runs after casper mounts the live root. Sets up dotfiles, debug mode,
# and the boot splash. Installation is handled by the parent menu in
# the running app (parent_menu.py), not by this hook.

PREREQ=""
DESCRIPTION="Setting up Purple Computer..."

prereqs() { echo "$PREREQ"; }

case "$1" in
    prereqs)
        prereqs
        exit 0
        ;;
esac

# Source casper functions (required for casper-bottom scripts)
. /scripts/casper-functions

log_begin_msg "$DESCRIPTION"

purple_log() {
    echo "[PURPLE] $1" >/dev/console 2>&1 || echo "[PURPLE] $1"
}

purple_log "=== Purple Computer Live Boot Hook (casper-bottom) ==="

# Restore dotfiles that casper's adduser overwrites with skeleton copies.
# Canonical versions are stored in /etc/purple/ (which casper doesn't touch).
mkdir -p /root/home/purple
cp /root/etc/purple/xinitrc /root/home/purple/.xinitrc
chmod +x /root/home/purple/.xinitrc
touch /root/home/purple/.hushlogin
chroot /root chown 1000:1000 /home/purple/.xinitrc /home/purple/.hushlogin  # the initrd's busybox has no chown
purple_log "Restored dotfiles from /etc/purple/"

# Debug mode: create flag file and enable SysRq + verbose logging. Entered by
# the debug GRUB entries or by holding P while turning on (initramfs check).
# getty@tty2 is enabled at build time for both ISOs (00-build-golden-image.sh).
if grep -q "purple.debug=1" /proc/cmdline 2>/dev/null || [ -e /run/purple/debug-key ]; then
    touch /root/opt/purple/debug
    cat > /root/etc/sysctl.d/99-purple-zzz-debug.conf << 'SYSCTL_EOF'
kernel.printk = 7 4 1 7
kernel.sysrq = 1
SYSCTL_EOF
    purple_log "DEBUG MODE: created /opt/purple/debug, enabled SysRq, verbose logging"
fi

# Show boot splash on tty1: purple background with friendly message.
# Console output goes to tty63 (scratch VT, never foregrounded), so tty1 is ours.
# \033]P0 redefines VT palette color 0 (black) to our purple (#2d1b4e).
printf '\033]P02d1b4e\033[H\033[2J\033[97m\033[5;7H Welcome to Purple Computer!\033[7;7H Starting up...\033[0m' > /dev/tty1 2>/dev/null

. /scripts/purple-initramfs && purple_stick_report "casper-bottom done, starting the system" || true

log_end_msg
exit 0
HOOK_EOF

    chmod +x "$HOOK_DIR/80_purple_installer"
}

create_install_script() {
    local DEST="$1"

    # Copy the install script to the payload directory
    cp "$SCRIPT_DIR/install.sh" "$DEST/install.sh"
    chmod +x "$DEST/install.sh"
}

# Blank casper's 13swap script, which swapons any swap partition it finds on
# the internal disk (e.g. from an old dual-boot Linux install). That writes to
# a disk the user never agreed to touch, and active swap held the old
# partition table so install.sh's repartition failed (seen in the field).
# This casper version has no noswap cmdline option, so blanking is the fix.
neuter_casper_swap() {
    local swap_script="$1/scripts/casper-bottom/13swap"
    if [ -f "$swap_script" ]; then
        printf '#!/bin/sh\nexit 0\n' > "$swap_script"
        log_info "Neutered casper-bottom/13swap (no swap activation on internal disks)"
    else
        log_info "WARNING: casper-bottom/13swap not found; swap may auto-activate at boot"
    fi
}

# Prepend the kernel router (config/grub/purple-router.cfg) to a grub.cfg. A
# 32-bit CPU whose i386 payload isn't on this ISO (fast builds) gets a friendly
# "too old" screen instead of the silent hang an amd64 kernel causes there.
prepend_router() {
    local cfg="$1"
    local tmp="${cfg}.router"
    cat > "$tmp" << 'ROUTER'
source $prefix/purple-router.cfg
set purple_boot=casper
export purple_boot
if [ "$purple_variant" = "-i386" ]; then
    set purple_boot=purple-live
    if [ ! -f /casper/vmlinuz-i386 ]; then
        clear
        echo ""
        echo "    So sorry! Purple does not support this computer."
        echo ""
        echo "    This machine uses an older kind of chip that Purple"
        echo "    cannot run on. Most laptops made in the last 15 years"
        echo "    or so will work."
        echo "    (Technical: this is a 32-bit CPU. Purple needs 64-bit.)"
        echo ""
        echo "    Email support@purplecomputer.org for a full refund,"
        echo "    or just to talk through options. Happy to help!"
        echo ""
        echo "    It is safe to turn this computer off now."
        echo ""
        sleep --interruptible 86400
        halt
    fi
fi
if [ ! -f /casper/vmlinuz$purple_variant ]; then
    clear
    echo ""
    echo "    So sorry! This Purple Key is missing a file"
    echo "    it needs for this computer, so Purple cannot start."
    echo "    (Technical: /casper/vmlinuz$purple_variant is not on the Key.)"
    echo ""
    echo "    Email support@purplecomputer.org and we will send"
    echo "    a replacement. Happy to help!"
    echo ""
    echo "    It is safe to turn this computer off now."
    echo ""
    sleep --interruptible 86400
    halt
fi

ROUTER

    cat "$cfg" >> "$tmp"
    mv "$tmp" "$cfg"
}

# purple.toram=1 (debug menu): copy the live squashfs into RAM in one
# sequential pass before casper mounts it, so a stick the laptop cannot read
# reliably is never read again for the system. A failed copy says where the
# stick broke (bytes copied) and the boot continues from the stick so the
# usual errors still show. Needs the squashfs plus 768M free; skips otherwise.
add_purple_initramfs_hooks() {
    local casper="$1/scripts/casper" line
    line='    mount_images_in_directory "${livefs_root}" "${rootmnt}"'
    grep -qxF "$line" "$casper" || { echo "ERROR: casper script changed, cannot add the Purple initramfs hooks"; exit 1; }
    rm -rf "$WORK_DIR/sq-keyheld"
    unsquashfs -d "$WORK_DIR/sq-keyheld" "$LIVE_SQUASHFS" opt/purple/bin/purple-keyheld >/dev/null
    cp "$WORK_DIR/sq-keyheld/opt/purple/bin/purple-keyheld" "$1/purple-keyheld" || { echo "ERROR: golden image has no purple-keyheld (rerun step 0)"; exit 1; }
    chmod +x "$1/purple-keyheld"
    rm -rf "$WORK_DIR/sq-keyheld"
    cat > "$1/scripts/purple-initramfs" << 'HOOKS_EOF'
# Console for the video, /dev/kmsg for dmesg and the PURPLE-LOG report.
purple_say() { echo "Purple: $1"; echo "purple-initramfs: $1" > /dev/kmsg 2>/dev/null; }

# "Hold P while turning it on", checked by Linux in case the firmware never
# handed the key to GRUB's hotkey. Puts the kernel log on the panel from here
# on (earlier lines replayed) and leaves a marker that casper-bottom turns
# into the debug flag. The GRUB path is the full one; this one cannot change
# kernel arguments, so it is the verbose boot without the USB workarounds.
purple_debug_if_key_held() {
    grep -qw purple.debug=1 /proc/cmdline && return 0
    /purple-keyheld 25 2>/dev/null || return 0
    mkdir -p /run/purple && touch /run/purple/debug-key
    dmesg -n 7 2>/dev/null
    chvt 63 2>/dev/null
    dmesg > /dev/tty63 2>/dev/null
    purple_say "P was held while starting: kernel log on screen, debug mode on"
}

# PURPLE-LOG written from inside the initramfs: casper's log and dmesg so
# far, into this start's report region of the preallocated file. Every write
# is in place (1<> and dd conv=notrunc never truncate, and dd's count keeps it
# inside the region), so the file's sectors never move and purple-stick-log
# can keep writing them raw. The first call claims the start number: it bumps
# the header's count and leaves it in /run for purple-stick-log. That replaces
# the text seconds after systemd starts, so this is what a customer finds when
# boot never got that far. Sizes match purple-stick-log.py.
purple_stick_report() {
    grep -qw purple.nowrite=1 /proc/cmdline && return 0
    local part mnt=/purple-stick f=/purple-stick/PURPLE-LOG r=/run/purple/stick-report head n
    part=$(blkid -L PURPLEUSB 2>/dev/null) || return 0
    mkdir -p "$mnt" /run/purple && mount -t exfat -o rw,noatime "$part" "$mnt" 2>/dev/null || return 0
    [ -f "$f" ] || { umount "$mnt"; return 0; }
    if [ -s /run/purple/stick-start ]; then
        read -r n < /run/purple/stick-start
    else
        { IFS= read -r head; read -r n; } < "$f"
        n=${n#starts: }
        case "$n" in ''|*[!0-9]*) n=0 ;; esac  # a bad number would abort this shell in $(( ))
        n=$((n + 1))
        printf '%s\nstarts: %-10d' "$head" "$n" 1<> "$f"
        echo "$n" > /run/purple/stick-start
    fi
    {
        echo "start $n of this stick"
        echo "purple-initramfs: $1 (uptime $(cut -d' ' -f1 /proc/uptime)s)"
        echo "Written before Purple's own services started. If this text is still here,"
        echo "boot never got past mounting the system from the stick."
        echo "machine: $(cat /sys/class/dmi/id/sys_vendor /sys/class/dmi/id/product_name 2>/dev/null | tr '\n' ' ')"
        echo "cmdline: $(cat /proc/cmdline)"
        echo; echo "===== casper log ====="; tail -c 200000 /casper.log 2>/dev/null
        echo; echo "===== dmesg ====="; dmesg 2>/dev/null | tail -c 700000
        echo; echo "===== end of this report: any text below it is from an earlier start ====="
    } > "$r" 2>&1
    dd if="$r" of="$f" bs=4096 seek=$(( 1 + (n - 1) % 8 * 384 )) count=256 conv=notrunc 2>/dev/null
    rm -f "$r"
    umount "$mnt" 2>/dev/null
}

# The install image too, while the stick is reading well, into the tmpfs
# install.sh reads it from (/run moves to the real root). install.sh checks
# every range against the manifest and rereads only a bad one from the stick.
purple_install_image_to_ram() {
    local dir=/run/purple-stage need free
    [ -f "$1" ] || return 0
    need=$(( $(stat -c %s "$1") / 1024 + 1024 ))
    free=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
    [ "$free" -ge $(( need + 786432 )) ] || { purple_say "not enough memory to copy the install image too, installing will read it from the stick"; return 0; }
    mkdir -p "$dir" && mount -t tmpfs -o size=${need}k tmpfs "$dir" || return 0
    if dd if="$1" of="$dir/purple-os.img.zst" bs=1048576; then
        purple_say "install image copied into memory too"
    else
        purple_say "could not copy the install image, installing will read it from the stick"
        umount "$dir"
    fi
}

purple_squashfs_to_ram() {
    grep -qw purple.toram=1 /proc/cmdline || return 0
    local src="$1/$LIVE_MEDIA_PATH" ram=/purple-ram need free t0 f
    need=$(( $(stat -c %s "$src/filesystem.squashfs") / 1024 + 65536 ))
    free=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
    if [ "$free" -lt $(( need + 786432 )) ]; then
        purple_say "not enough memory to copy the system into RAM (${free}k free, need ${need}k + 768M), reading from the stick instead"
        return 0
    fi
    mkdir -p "$ram" && mount -t tmpfs -o size=${need}k tmpfs "$ram" || return 0
    purple_say "copying the system ($(( need / 1024 )) MB) from the Purple Key into memory..."
    t0=$(cut -d. -f1 /proc/uptime)
    if dd if="$src/filesystem.squashfs" of="$ram/filesystem.squashfs" bs=1048576; then
        for f in "$src"/*; do
            case "$f" in */filesystem.squashfs|*/vmlinuz*|*/initrd*) ;; *) cp -a "$f" "$ram/" ;; esac
        done
        mount -o bind "$ram" "$src"
        purple_say "copy done in $(( $(cut -d. -f1 /proc/uptime) - t0 ))s, the Purple Key is no longer read for the system"
        purple_install_image_to_ram "$1/purple/purple-os.img.zst"
    else
        purple_say "THE PURPLE KEY COULD NOT BE READ after $(stat -c %s "$ram/filesystem.squashfs") bytes of the system image, continuing from the Key"
        umount "$ram"
    fi
}
HOOKS_EOF
    sed -i "s|^$line\$|    . /scripts/purple-initramfs; purple_debug_if_key_held; purple_stick_report \"system image found on the stick\"; purple_squashfs_to_ram \"\${livefs_root}\"; purple_stick_report \"about to mount the system\"\n&|" "$casper"
    log_info "Added the Purple initramfs hooks to casper (stick report, purple.toram)"
}

# Inject the Purple hooks into a casper initrd (boot splash, dotfiles,
# debug mode, no swap activation) and repack it in place.
write_purple_menu_cfg() {
    cat > "$1" << 'GRUB_MENU'
# Purple Computer boot menu: shown on every boot by the debug ISO, and by the
# standard ISO when P is held while turning on (hotkey in grub.cfg). Worded
# for a parent following support's instructions; the masked services are
# explained in grub.cfg. Everything past the first four entries is for us.

set timeout=10
set timeout_style=menu
set default=0

set purple_debug_args="i915.enable_psr=0 i915.enable_fbc=0 systemd.show_status=true username=purple cloud-init=disabled systemd.mask=subiquity.service systemd.mask=snapd.service systemd.mask=snapd.socket systemd.mask=ssh.service systemd.mask=ssh.socket systemd.mask=udisks2.service systemd.mask=casper-md5check.service purple.debug=1"
set purple_normal_args="i915.enable_psr=0 i915.enable_fbc=0 quiet loglevel=0 systemd.show_status=false vt.global_cursor_default=0 console=tty63 console=ttyS0,115200 username=purple cloud-init=disabled systemd.mask=subiquity.service systemd.mask=snapd.service systemd.mask=snapd.socket systemd.mask=ssh.service systemd.mask=ssh.socket systemd.mask=udisks2.service systemd.mask=casper-md5check.service vt.default_red=0x2d,0xaa,0x00,0xaa,0x00,0xaa,0x00,0xaa,0x55,0xff,0x55,0xff,0x55,0xff,0x55,0xff vt.default_grn=0x1b,0x00,0xaa,0x55,0x00,0x00,0xaa,0xaa,0x55,0x55,0xff,0xff,0x55,0x55,0xff,0xff vt.default_blu=0x4e,0x00,0x00,0x00,0xaa,0xaa,0xaa,0xaa,0x55,0x55,0x55,0x55,0xff,0xff,0xff,0xff"
# The submenu opens a new scope that only keeps exported variables.
export purple_debug_args purple_normal_args

menuentry "Troubleshooting: start Purple and show what's happening" {
    set gfxpayload=keep
    linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args ---
    initrd /casper/initrd$purple_variant
}

# Every USB read-error (-5) workaround at once, so a customer boots one time:
# the 24.04 kernel turns the Intel IOMMU on by default, some xHCI controllers
# mishandle DMA above 4GB (quirks bit 23 = XHCI_NO_64BIT_SUPPORT), USB
# autosuspend and PCIe power saving can drop a stick mid-boot, and
# purple.toram reads the system into RAM in one pass so the stick is not read
# again. log_buf_len keeps the whole kernel log for PURPLE-LOG.
menuentry "Troubleshooting: try every fix for USB drive problems" {
    set gfxpayload=keep
    linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args intel_iommu=off xhci_hcd.quirks=0x800000 usbcore.autosuspend=-1 pcie_aspm=off purple.toram=1 log_buf_len=8M ---
    initrd /casper/initrd$purple_variant
}

menuentry "Start Purple normally" {
    set gfxpayload=keep
    linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_normal_args ---
    initrd /casper/initrd$purple_variant
}

source /boot/grub/purple-ahci-switch.cfg

submenu "More options (for support)" {
    # For testing a Key that will still ship: nopersistent keeps casper from
    # making or using its log partition, purple.nowrite=1 stops Purple's own
    # writers (PURPLE-LOG, PURPLE-SAVE, the admin menu's switches).
    menuentry "Start Purple without changing this Key" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_normal_args nopersistent purple.nowrite=1 ---
        initrd /casper/initrd$purple_variant
    }

    menuentry "Keyboard test" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args purple.inputtest=1 ---
        initrd /casper/initrd$purple_variant
    }

    # One USB workaround each, for narrowing down which one mattered.
    menuentry "USB fix: IOMMU off" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args intel_iommu=off ---
        initrd /casper/initrd$purple_variant
    }

    menuentry "USB fix: USB 32-bit DMA" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args xhci_hcd.quirks=0x800000 ---
        initrd /casper/initrd$purple_variant
    }

    menuentry "USB fix: IOMMU off + USB 32-bit DMA" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args intel_iommu=off xhci_hcd.quirks=0x800000 ---
        initrd /casper/initrd$purple_variant
    }

    menuentry "USB fix: copy into memory only" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args purple.toram=1 ---
        initrd /casper/initrd$purple_variant
    }

    menuentry "Recovery shell" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args i915.enable_psr=0 i915.enable_fbc=0 single username=purple cloud-init=disabled systemd.mask=subiquity.service systemd.mask=snapd.service systemd.mask=casper-md5check.service purple.debug=1 ---
        initrd /casper/initrd$purple_variant
    }

    menuentry "Test the error screen" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args purple.failx11=1 ---
        initrd /casper/initrd$purple_variant
    }

    set purple_ahci_switch_undo=1
    source /boot/grub/purple-ahci-switch.cfg

    menuentry "Test an install failure" {
        set gfxpayload=keep
        linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args $purple_debug_args purple.failinstall=1 ---
        initrd /casper/initrd$purple_variant
    }

    menuentry "Boot from next volume" {
        exit
    }

    menuentry "UEFI Firmware Settings" {
        fwsetup
    }
}
GRUB_MENU
}

patch_casper_initrd() {
    local INITRD_PATH="$1"
    # Extract initramfs (Ubuntu uses concatenated cpio archives)
    rm -rf "$WORK_DIR/initrd-work"; mkdir -p "$WORK_DIR/initrd-work"; cd "$WORK_DIR/initrd-work"
    unmkinitramfs "$INITRD_PATH" .

    # Find the main initramfs directory (contains /scripts)
    MAIN_DIR=""
    for dir in main early early2 early3; do
        if [ -d "$dir/scripts" ]; then
            MAIN_DIR="$dir"
            break
        fi
    done

    if [ -z "$MAIN_DIR" ]; then
        # Single archive format
        if [ -d "scripts" ]; then
            MAIN_DIR="."
        else
            echo "ERROR: Cannot find scripts directory in initramfs"
            ls -la
            exit 1
        fi
    fi

    log_info "Main initramfs directory: $MAIN_DIR"

    # Add early splash: paint tty1 purple immediately so the user never sees
    # a black screen. This runs in init-top, before casper mounts anything.
    # (Don't write files to /run here, they're lost during switch_root.)
    log_info "Adding early splash to init-top..."
    mkdir -p "$MAIN_DIR/scripts/init-top"
    cat > "$MAIN_DIR/scripts/init-top/01_purple_splash" << 'SPLASH_EOF'
#!/bin/sh
PREREQ=""
prereqs() { echo "$PREREQ"; }
case "$1" in prereqs) prereqs; exit 0;; esac
# Redefine VT color 0 (black) to purple (#2d1b4e), clear tty1, show message.
# This is the earliest point we control the screen after GRUB hands off.
printf '\033]P02d1b4e\033[H\033[2J\033[97m\033[5;7H Welcome to Purple Computer!\033[7;7H Starting up...\033[0m' > /dev/tty1 2>/dev/null
SPLASH_EOF
    chmod +x "$MAIN_DIR/scripts/init-top/01_purple_splash"

    # Add to init-top ORDER file if it exists
    INIT_TOP_ORDER="$MAIN_DIR/scripts/init-top/ORDER"
    if [ -f "$INIT_TOP_ORDER" ]; then
        # Insert at the beginning (after any existing first line)
        sed -i '1a /scripts/init-top/01_purple_splash' "$INIT_TOP_ORDER"
    fi

    # Add our hook script to casper-bottom (NOT init-top)
    #
    # CRITICAL: casper-bottom runs AFTER the live root and /run are set up.
    # Files written to /run in init-top are LOST during switch_root.
    # This is why our previous implementation failed.
    log_info "Adding Purple installer hook to casper-bottom..."
    mkdir -p "$MAIN_DIR/scripts/casper-bottom"
    create_live_boot_hook "$MAIN_DIR/scripts/casper-bottom"

    # CRITICAL: Add our script to the ORDER file
    # Casper uses this file to determine which scripts to run and in what order.
    # Scripts not listed in ORDER are silently ignored!
    # We insert our script before 99casperboot (the final script)
    ORDER_FILE="$MAIN_DIR/scripts/casper-bottom/ORDER"
    if [ -f "$ORDER_FILE" ]; then
        log_info "Adding 80_purple_installer to casper-bottom ORDER file..."
        # Insert before the 99casperboot line
        sed -i '/99casperboot/i /scripts/casper-bottom/80_purple_installer "$@"\n[ -e /conf/param.conf ] && . /conf/param.conf' "$ORDER_FILE"
    else
        log_info "WARNING: ORDER file not found, script may not run"
    fi

    # Remove Ubuntu Server's layered squashfs config.
    # Without this, casper looks for ubuntu-server-minimal.ubuntu-server.*.squashfs
    # layers instead of mounting our single filesystem.squashfs.
    if [ -f "$MAIN_DIR/conf/conf.d/default-layer.conf" ]; then
        log_info "Removing default-layer.conf (disabling multi-layer squashfs)..."
        rm "$MAIN_DIR/conf/conf.d/default-layer.conf"
    fi

    add_purple_initramfs_hooks "$MAIN_DIR"

    neuter_casper_swap "$MAIN_DIR"

    # Repack initramfs
    log_info "Repacking initramfs..."

    # Ubuntu's initrd is typically: early (microcode) + early2 + early3 + main
    # We need to recreate this structure
    NEW_INITRD="$WORK_DIR/new-initrd"
    rm -f "$NEW_INITRD"

    # Repack each component
    for component in early early2 early3; do
        if [ -d "$component" ]; then
            (cd "$component" && find . -print0 | cpio --null -o -H newc 2>/dev/null) >> "$NEW_INITRD"
        fi
    done

    # Repack main (compressed with zstd for Ubuntu 24.04)
    if [ "$MAIN_DIR" = "main" ]; then
        (cd main && find . -print0 | cpio --null -o -H newc 2>/dev/null | zstd -${ZSTD_LEVEL} -T0) >> "$NEW_INITRD"
    elif [ "$MAIN_DIR" = "." ]; then
        # Single archive, compress the whole thing
        (find . -print0 | cpio --null -o -H newc 2>/dev/null | zstd -${ZSTD_LEVEL} -T0) > "$NEW_INITRD"
    fi

    # Replace initrd in ISO
    cp "$NEW_INITRD" "$INITRD_PATH"
    log_info "Initramfs modified successfully"
}

main() {
    log_step "Purple Computer ISO Remaster (Live Boot + Optional Install)"
    log_info "Architecture: Live boot default, install via GRUB menu option"

    if [ "$EUID" -ne 0 ]; then
        echo "This script must be run as root"
        exit 1
    fi

    # Check for golden image
    if [ ! -f "$GOLDEN_IMAGE" ]; then
        echo "ERROR: Golden image not found: $GOLDEN_IMAGE"
        echo "Run step 0 first: ./build-all.sh 0"
        exit 1
    fi

    # Check for live squashfs
    LIVE_SQUASHFS="${BUILD_DIR}/filesystem.squashfs"
    LIVE_SIZE="${BUILD_DIR}/filesystem.size"

    if [ ! -f "$LIVE_SQUASHFS" ]; then
        echo "ERROR: Live squashfs not found: $LIVE_SQUASHFS"
        echo "Run step 0 first: ./build-all.sh 0"
        exit 1
    fi

    # Setup directories
    mkdir -p "$WORK_DIR"
    mkdir -p "$OUTPUT_DIR"

    # Step 1: Download Ubuntu Server ISO if needed
    log_step "1/11: Checking Ubuntu Server ISO..."
    if [ -f "$UBUNTU_ISO" ]; then
        log_info "Using cached ISO: $UBUNTU_ISO"
    else
        log_info "Downloading Ubuntu Server ISO..."
        wget -O "$UBUNTU_ISO.part" "$UBUNTU_ISO_URL"
        echo "$UBUNTU_ISO_SHA256  $UBUNTU_ISO.part" | sha256sum -c --quiet
        mv "$UBUNTU_ISO.part" "$UBUNTU_ISO"
    fi
    log_info "ISO size: $(du -h "$UBUNTU_ISO" | cut -f1)"

    # Step 2: Setup working directories
    log_step "2/11: Setting up working directories..."
    rm -rf "$WORK_DIR/iso-mount" "$WORK_DIR/iso-new" "$WORK_DIR/initrd-work"
    mkdir -p "$WORK_DIR/iso-mount" "$WORK_DIR/iso-new" "$WORK_DIR/initrd-work"

    # Step 3: Mount and copy ISO contents
    log_step "3/11: Extracting ISO contents..."
    mount -o loop,ro "$UBUNTU_ISO" "$WORK_DIR/iso-mount"

    # Copy everything from ISO
    # pool/dists: Ubuntu Server's 1.5GB apt repo, read only by the subiquity
    # installer we replaced
    rsync -a --info=progress2 --exclude=pool --exclude=dists "$WORK_DIR/iso-mount/" "$WORK_DIR/iso-new/"

    # Step 4: Replace squashfs with Purple Computer
    log_step "4/11: Replacing squashfs with Purple Computer..."
    # Remove ALL Ubuntu Server squashfs files and replace with ours.
    # Casper reads install-sources.yaml to know which layers to mount.
    rm -f "$WORK_DIR/iso-new/casper/"*.squashfs
    rm -f "$WORK_DIR/iso-new/casper/"*.squashfs.gpg
    rm -f "$WORK_DIR/iso-new/casper/"*.manifest
    rm -f "$WORK_DIR/iso-new/casper/"*.size
    cp "$LIVE_SQUASHFS" "$WORK_DIR/iso-new/casper/filesystem.squashfs"
    cp "$LIVE_SIZE" "$WORK_DIR/iso-new/casper/filesystem.size"

    # Rewrite install-sources.yaml to point at our single squashfs
    SQUASHFS_SIZE=$(stat -c%s "$LIVE_SQUASHFS")
    cat > "$WORK_DIR/iso-new/casper/install-sources.yaml" << SOURCES_EOF
- default: true
  id: purple-computer
  name:
    en: Purple Computer
  path: filesystem.squashfs
  size: ${SQUASHFS_SIZE}
  type: fsimage
  variant: server
SOURCES_EOF
    log_info "Squashfs replaced ($(du -h "$LIVE_SQUASHFS" | cut -f1))"

    # Replace the ISO's kernel and initrd with ours from the squashfs.
    # Everything must come from one source to avoid version mismatches.
    # The squashfs has casper installed, so its initrd supports live boot.
    # Use unsquashfs (no loop device needed, works reliably in Docker).
    log_info "Extracting kernel and initrd from squashfs..."
    SQEXT="$WORK_DIR/sq-extract"
    unsquashfs -d "$SQEXT" "$LIVE_SQUASHFS" boot/

    # Follow symlinks to get the actual versioned files. The golden image
    # carries two kernels (stock and -t2); the router picks one at boot.
    for variant in "" -t2; do
        if [ ! -f "$SQEXT/boot/vmlinuz$variant" ]; then
            echo "ERROR: golden image has no vmlinuz$variant (stale step-0 cache?). Run step 0 first: ./build-all.sh 0"
            exit 1
        fi
        cp -L "$SQEXT/boot/vmlinuz$variant" "$WORK_DIR/iso-new/casper/vmlinuz$variant"
        cp -L "$SQEXT/boot/initrd.img$variant" "$WORK_DIR/iso-new/casper/initrd$variant"
        log_info "  Kernel${variant}: $(readlink "$SQEXT/boot/vmlinuz$variant")"
    done
    cp "$SQEXT/boot/grub/purple-newkernel-gpus.cfg" "$WORK_DIR/iso-new/boot/grub/"
    [ -f "$WORK_DIR/iso-new/boot/grub/x86_64-efi/setpci.mod" ] \
        || { echo "ERROR: the Key has no setpci.mod for the router's graphics chip check"; exit 1; }

    rm -rf "$SQEXT"

    # Read back the build version baked into the image (build-<githash>-<date>,
    # written to /etc/purple-version by 00-build-golden-image.sh). This is the
    # authoritative "what's actually on the drive" version. We drop it beside the
    # finished ISO as a .version sidecar so flashing tools report the commit the
    # ISO was built from, not whatever happens to be checked out at flash time.
    rm -rf "$WORK_DIR/sq-version"
    BUILD_VERSION="unknown"
    BUILD_COMMIT="unknown"
    if unsquashfs -d "$WORK_DIR/sq-version" "$LIVE_SQUASHFS" etc/purple-version etc/purple-commit >/dev/null 2>&1; then
        [ -f "$WORK_DIR/sq-version/etc/purple-version" ] && BUILD_VERSION="$(cat "$WORK_DIR/sq-version/etc/purple-version")"
        [ -f "$WORK_DIR/sq-version/etc/purple-commit" ] && BUILD_COMMIT="$(cat "$WORK_DIR/sq-version/etc/purple-commit")"
    fi
    rm -rf "$WORK_DIR/sq-version"
    log_info "Build version (from image): $BUILD_VERSION (commit $BUILD_COMMIT)"

    # Debian i386 payload for 32-bit CPUs (built by 00-build-golden-image.sh
    # with PURPLE_ARCH=i386). Optional: fast builds skip it, and the router
    # then shows the "too old" screen on those machines.
    if [ -f "$BUILD_DIR/i386/purple-os.img.zst" ]; then
        log_info "Adding i386 payload (live squashfs + install image)..."
        cp "$BUILD_DIR/i386/vmlinuz" "$WORK_DIR/iso-new/casper/vmlinuz-i386"
        cp "$BUILD_DIR/i386/initrd" "$WORK_DIR/iso-new/casper/initrd-i386"
        mkdir -p "$WORK_DIR/iso-new/purple32"
        cp "$BUILD_DIR/i386/filesystem.squashfs" "$BUILD_DIR/i386/purple-os.img.zst" "$BUILD_DIR/i386/purple-os.img.zst.size" "$WORK_DIR/iso-new/purple32/"

        I386_COMMIT=$(cat "$BUILD_DIR/i386/purple-os.img.zst.commit" 2>/dev/null || echo unknown)
        if [ "$I386_COMMIT" != "$BUILD_COMMIT" ]; then
            if [ "${FAST_BUILD:-0}" = "1" ]; then
                log_info "WARNING: i386 payload is from commit $I386_COMMIT, amd64 from $BUILD_COMMIT (fast builds reuse the last i386 image)"
            else
                echo "ERROR: i386 payload is from commit $I386_COMMIT but the amd64 image is from $BUILD_COMMIT."
                echo "  Its installer initrd may lack a tool this install.sh needs. Run a full build (step 0), or FAST_BUILD=1 to accept it."
                exit 1
            fi
        fi

    fi


    # Step 5: Extract and modify initramfs (boot splash, dotfiles, debug mode)
    log_step "5/11: Modifying initramfs..."

    for variant in "" -t2; do
        log_info "Patching initrd$variant..."
        patch_casper_initrd "$WORK_DIR/iso-new/casper/initrd$variant"
    done

    # Step 6: Add payload to ISO
    log_step "6/11: Adding payload to ISO..."

    PAYLOAD_DIR="$WORK_DIR/iso-new/purple"
    mkdir -p "$PAYLOAD_DIR"

    # Copy golden image
    log_info "Copying golden image (this takes a while)..."
    cp "$GOLDEN_IMAGE" "$PAYLOAD_DIR/purple-os.img.zst"
    cp "${GOLDEN_IMAGE}.size" "$PAYLOAD_DIR/purple-os.img.zst.size" 2>/dev/null || true
    # Manifest: range size in bytes, then one sha256 per range of the
    # compressed image. install.sh reads the image into RAM range by range
    # against it before wiping the disk, and takes a bad range from the backup
    # copy on with-backup ISOs.
    RANGE_BYTES=$((4*1024*1024))
    { echo "$RANGE_BYTES"; split -b "$RANGE_BYTES" --filter='sha256sum' "$GOLDEN_IMAGE"; } \
        > "$PAYLOAD_DIR/purple-os.img.zst.manifest"

    # Copy install script
    create_install_script "$PAYLOAD_DIR"

    # Unmount source ISO
    umount "$WORK_DIR/iso-mount"

    # Step 7: Replace GRUB config with live boot default + optional install
    log_step "7/11: Configuring GRUB boot menu..."

    GRUB_CFG="$WORK_DIR/iso-new/boot/grub/grub.cfg"
    if [ -f "$GRUB_CFG" ]; then
        log_info "Replacing GRUB config with Purple boot menu..."
        cp /purple-src/config/grub/purple-router.cfg /purple-src/config/grub/purple-variants.cfg \
            /purple-src/config/grub/purple-ahci-switch.cfg "$WORK_DIR/iso-new/boot/grub/"
        /purple-src/build-scripts/efi/build.sh "$WORK_DIR/iso-new/boot/grub/purple-setvar.efi"

        # Backup original
        cp "$GRUB_CFG" "${GRUB_CFG}.orig"

        # Replace with live-boot-default GRUB config
        cat > "$GRUB_CFG" << 'GRUB_PURPLE'
# Purple Computer - GRUB Configuration
# Default: live boot (no install, no disk writes)
# Optional: install to internal disk
#
# Masked services (systemd.mask=...):
#   subiquity, snapd: Ubuntu Server installer (not needed)
#   ssh: no network access
#   udisks2: prevents auto-mounting internal disk
#   casper-md5check: reads the entire squashfs at boot to verify its checksum.
#     Disabled because: (1) if the squashfs is corrupted, the system is already
#     broken (casper mounts it as root, so corrupted files cause crashes whether
#     or not the check ran), (2) the check only logs a warning, it doesn't prevent
#     boot or fix anything, (3) it adds 30-90s of boot time reading the full USB.

# Boot immediately. Purple background is handled by VT palette (kernel params)
# and init-top splash, not GRUB gfxterm (which flashes gray during init).
set timeout=0
set timeout_style=hidden
set default=0

# i915.enable_psr/fbc=0: stops the partial-redraw checkerboard on old Intel
# MacBook panels. Intel-only no-op elsewhere. See guides/intel-display-tuning.md
# console=tty63: route framebuffer kernel messages to a scratch VT that's never
# foregrounded, so late systemd-shutdown loop0-busy warnings don't paint the panel
# at power-off. tty2 keeps its recovery getty (a separate unit, not the console).
menuentry "Purple Computer" {
    set gfxpayload=keep
    linux /casper/vmlinuz$purple_variant boot=$purple_boot $purple_args i915.enable_psr=0 i915.enable_fbc=0 quiet loglevel=0 systemd.show_status=false vt.global_cursor_default=0 console=tty63 console=ttyS0,115200 username=purple cloud-init=disabled systemd.mask=subiquity.service systemd.mask=snapd.service systemd.mask=snapd.socket systemd.mask=ssh.service systemd.mask=ssh.socket systemd.mask=udisks2.service systemd.mask=casper-md5check.service vt.default_red=0x2d,0xaa,0x00,0xaa,0x00,0xaa,0x00,0xaa,0x55,0xff,0x55,0xff,0x55,0xff,0x55,0xff vt.default_grn=0x1b,0x00,0xaa,0x55,0x00,0x00,0xaa,0xaa,0x55,0x55,0xff,0xff,0x55,0x55,0xff,0xff vt.default_blu=0x4e,0x00,0x00,0x00,0xaa,0xaa,0xaa,0xaa,0x55,0x55,0x55,0x55,0xff,0xff,0xff,0xff ---
    initrd /casper/initrd$purple_variant
}

# Hold P while turning the computer on: the key waits in the firmware's input
# buffer and GRUB's single poll before the zero timeout matches this hotkey,
# so the full menu opens with no delay on ordinary boots. Firmware that drops
# the key is covered by the initramfs check (purple_debug_if_key_held).
menuentry "Boot menu (hold P while turning on)" --hotkey=p {
    configfile /boot/grub/purple-menu.cfg
}

menuentry "Boot from next volume" {
    exit
}

menuentry "UEFI Firmware Settings" {
    fwsetup
}
GRUB_PURPLE

        write_purple_menu_cfg "$WORK_DIR/iso-new/boot/grub/purple-menu.cfg"

        prepend_router "$GRUB_CFG"
        log_info "GRUB config replaced (live boot default)"
    else
        log_info "WARNING: GRUB config not found at expected location"
        ls -la "$WORK_DIR/iso-new/boot/grub/" 2>/dev/null || true
    fi

    # NOTE: Ubuntu Server 24.04 uses GRUB for both BIOS and UEFI boot (not isolinux).
    # Boot configuration is preserved via xorriso's -boot_image any replay.

    # Step 8: Patch EFI partition to suppress GRUB error during boot
    #
    # Ubuntu's grubx64.efi has an embedded config that checks -e "$prefix" on the
    # EFI partition. Since the EFI partition doesn't have /boot/grub/, GRUB prints
    # "error: file '/boot/' not found" before falling back to search /.disk/info.
    # Fix: add /boot/grub/grub.cfg to the EFI partition so the check passes and
    # GRUB chains to our real config without any visible error.
    log_step "8/11: Patching EFI partition..."

    # Build a fresh EFI image with latest signed binaries instead of patching the
    # ISO's tiny original. This avoids size constraints and path-guessing fragility.
    SIGNED_EFI="${BUILD_DIR}/signed-efi"
    if [ ! -f "$SIGNED_EFI/BOOTX64.EFI" ] || [ ! -f "$SIGNED_EFI/grubx64.efi" ]; then
        echo "ERROR: Signed EFI binaries not found in $SIGNED_EFI (golden image must be built first)"
        exit 1
    fi

    # Size the image to fit contents + generous padding (FAT overhead + future growth)
    EFI_CONTENT_KB=$(du -sk "$SIGNED_EFI" | cut -f1)
    EFI_SIZE_KB=$(( (EFI_CONTENT_KB + 512 + 63) / 64 * 64 ))  # round up to 64KB
    EFI_IMG="$WORK_DIR/efi-patched.img"
    dd if=/dev/zero of="$EFI_IMG" bs=1K count="$EFI_SIZE_KB" 2>/dev/null
    mkfs.vfat -F 12 "$EFI_IMG" >/dev/null

    EFI_MNT="$WORK_DIR/efi-mount"
    mkdir -p "$EFI_MNT"
    mount -o loop "$EFI_IMG" "$EFI_MNT"

    # Standard UEFI fallback path: /EFI/BOOT/
    mkdir -p "$EFI_MNT/EFI/BOOT"
    # BOOTIA32.EFI: unsigned i386-efi GRUB for 32-bit UEFI (2006-2008 Macs, Bay Trail)
    cp "$SIGNED_EFI"/* "$EFI_MNT/EFI/BOOT/"

    # Signed GRUB has prefix=/EFI/ubuntu compiled in. Also add /boot/grub/ as fallback.
    # Both chain to the ISO filesystem's real config. The hints name the device
    # GRUB was loaded from (this EFI image is on the same stick as the ISO), so
    # the usual case skips the scan of every internal disk and card reader;
    # a miss falls through to the same full search as before.
    mkdir -p "$EFI_MNT/EFI/ubuntu" "$EFI_MNT/boot/grub"
    for cfg in "$EFI_MNT/EFI/ubuntu/grub.cfg" "$EFI_MNT/boot/grub/grub.cfg"; do
        cat > "$cfg" << 'EFI_GRUB_EOF'
insmod regexp
regexp --set=1:purple_disk '^([^,]+)' "$root"
search --file --set=root /.disk/info --hint=$purple_disk --hint=$purple_disk,gpt1 --hint=$purple_disk,msdos1
set prefix=($root)/boot/grub
source $prefix/grub.cfg
EFI_GRUB_EOF
    done

    umount "$EFI_MNT"
    rmdir "$EFI_MNT"
    log_info "Built fresh EFI image (${EFI_SIZE_KB}KB) with latest signed binaries"

    # Rufus ISO mode copies /EFI/boot from the ISO filesystem, and Rufus flags the
    # stock 2024 GRUB there as SBAT-revoked. Lowercase names match the stock tree.
    rm -rf "$WORK_DIR/iso-new/EFI/boot"
    mkdir -p "$WORK_DIR/iso-new/EFI/boot"
    for f in "$SIGNED_EFI"/*; do
        name=$(basename "$f")
        cp "$f" "$WORK_DIR/iso-new/EFI/boot/${name,,}"
    done

    # Third partition: an exFAT "basic data" volume named PURPLEUSB, which
    # Windows and macOS mount like any thumb drive (they hide the EFI partition).
    # exFAT, not FAT: firmware boot menus list every FAT partition on a USB
    # drive (AMI Aptio: "UEFI: <drive>, Partition 3") but has no exFAT driver.
    # It is what a parent sees when they plug the stick into a running computer,
    # so it carries the "turn it off first" instructions, and purple-stick-log
    # and purple-key-save write PURPLE-LOG and PURPLE-SAVE here during live boots. autorun.inf no
    # longer runs anything on modern Windows, but Explorer still shows its label.
    # 128MB: the log, PURPLE-SAVE, and room left for parents' Studio packs.
    LOG_IMG="$WORK_DIR/purpleusb.img"
    dd if=/dev/zero of="$LOG_IMG" bs=1M count=128 2>/dev/null
    mkfs.exfat -L PURPLEUSB "$LOG_IMG" >/dev/null
    LOG_MNT="$WORK_DIR/purpleusb-mount"
    mkdir -p "$LOG_MNT"
    mount -o loop "$LOG_IMG" "$LOG_MNT"
    printf '[autorun]\r\nlabel=Start Purple Computer\r\n' > "$LOG_MNT/autorun.inf"
    sed 's/$/\r/' > "$LOG_MNT/HOW TO START PURPLE.txt" << 'README_EOF'
HOW TO START PURPLE
Videos and help at purplecomputer.org/help

Purple does not open inside Windows or macOS. It starts instead of them,
while the computer is starting up. Don't worry: these steps do not change
your laptop permanently. Restart and it will be back to normal.

  1. Turn off the laptop.
  2. Plug in the Purple Key USB drive.
  3. Mac: hold Option and press Power. Keep Option held. Pick the USB
     or the orange icon.

     PC: don't turn it on yet! Get ready. Press Power and let go, then
     mash F12 and Esc like crazy. Keep going until a menu appears, then
     pick the USB drive from the menu.

     Surface: hold Volume Down and press Power. No key mashing or menus.
     Keep Volume Down pressed.

Which keys to mash? F12 and Esc are the most common. By brand:
  Dell, Lenovo, Acer: F12
  HP: Esc, then F9 when the menu appears
  ASUS: Esc
  Samsung, LG: F10
  Sony: F11

Another way, from inside Windows: Start Menu, click the Power icon, hold
Shift and click Restart. In the menu that appears: Troubleshoot, Advanced
Options, Use a device, then pick the USB drive.

Once Purple is running, use the Parent Menu (see the Quick Start Guide) to
install it permanently. It's easy!

Not working? Email support@purplecomputer.org and we will help.

Purple keeps what your kid made in a file called PURPLE-SAVE here, so
their work is still there next time. Please don't delete it.

(Technical: Purple writes a file called PURPLE-LOG here while it starts
up. Support may ask you to email it as an attachment; there is no need to
open it. Support may also ask you to hold the P key while turning the laptop
on, which shows a boot menu with extra options. Nothing on this drive needs
changing, and please don't format it.)
README_EOF
    # PURPLE-LOG: preallocated, a 4KB header with the start count, then 8
    # slots of a 1MB report region and a 512KB kernel log region (sizes in
    # purple-stick-log.py). The initramfs and purple-stick-log
    # write into it in place, the latter by raw sector writes, so nothing
    # stays mounted and no filesystem metadata changes while Purple runs. Written
    # sequentially onto a fresh filesystem so it is one contiguous run (exFAT
    # has no fallocate). Padded with newlines,
    # not spaces, so the unused space is empty lines rather than one huge one.
    # The header comes from purple-stick-log so cleanlog restores these exact bytes.
    LOG_HEAD=$(sed -n 's/^PRISTINE_HEAD = "\(.*\)"$/\1/p' /purple-src/scripts/purple-stick-log.py)
    [ -n "$LOG_HEAD" ] || { echo "ERROR: no PRISTINE_HEAD in purple-stick-log.py"; exit 1; }
    { echo "$LOG_HEAD"; printf 'starts: %-10d\n' 0
      head -c 12587008 /dev/zero | tr '\0' '\n'; } | head -c 12587008 > "$LOG_MNT/PURPLE-LOG"
    # PURPLE-SAVE: the first line, then zeros (two empty slots), written the
    # same way so it is one contiguous run purple-key-save can write in place.
    # Size is HEADER_BYTES + 2 * SLOT_BYTES in purple-key-save.py.
    SAVE_HEAD=$(sed -n 's/^PRISTINE_HEAD = "\(.*\)"$/\1/p' /purple-src/scripts/purple-key-save.py)
    [ -n "$SAVE_HEAD" ] || { echo "ERROR: no PRISTINE_HEAD in purple-key-save.py"; exit 1; }
    { echo "$SAVE_HEAD"; head -c 67112960 /dev/zero; } | head -c 67112960 > "$LOG_MNT/PURPLE-SAVE"
    umount "$LOG_MNT"
    rmdir "$LOG_MNT"

    # Step 9: Build normal ISO
    log_step "9/11: Building normal ISO..."

    ISO_STEM="$(planned_build_stem "$BUILD_COMMIT")"
    OUTPUT_ISO="$(variant_path "$ISO_STEM" standard)"

    # Build an installer ISO from the current iso-new tree via xorriso modify
    # mode (load original, update files, replace EFI image), with checksum and
    # build-version sidecars.
    build_installer_iso() {
        local out="$1" volid="$2"
        # Remove existing ISOs (xorriso can't overwrite)
        rm -f "$out" "${out}.sha256" "${out}.version" "${out}.commit"
        xorriso -indev "$UBUNTU_ISO" \
            -outdev "$out" \
            -volid "$volid" \
            -update_r "$WORK_DIR/iso-new" / \
            -boot_image any replay \
            -append_partition 2 0xEF "$EFI_IMG" \
            -append_partition 3 EBD0A0A2-B9E5-4433-87C0-68B6B72699C7 "$LOG_IMG"
        sha256sum "$out" > "${out}.sha256"
        echo "$BUILD_VERSION" > "${out}.version"
        echo "$BUILD_COMMIT" > "${out}.commit"
        log_info "Output: $out"
        log_info "Size: $(du -h "$out" | cut -f1)"
        log_info "SHA256: $(cat "${out}.sha256")"
    }

    build_installer_iso "$OUTPUT_ISO" "PURPLE_INSTALLER"
    log_info "Normal ISO built successfully!"

    # With-backup variant: same ISO plus a second copy of the golden image, so
    # install.sh can fall back if the primary copy decays on cheap USB flash
    # (seen in the field: zstd "Data corruption detected" weeks after a
    # verified flash). Must be a distinct inode, not a hardlink: xorriso stores
    # same-inode files as one extent, which would put both copies on the same
    # flash cells (reflink copies are distinct inodes, so they're fine).
    # Opt-in (PURPLE_WITH_BACKUP_ISO=1): only USBs flashed for shipping need
    # it; purple-build sets it automatically for non-fast builds.
    if [ "${PURPLE_WITH_BACKUP_ISO:-0}" = "1" ]; then
        log_info "Building with-backup ISO (adds a second golden image copy)..."
        cp --reflink=auto "$GOLDEN_IMAGE" "$PAYLOAD_DIR/purple-os-backup.img.zst"
        build_installer_iso "$(variant_path "$ISO_STEM" backup)" "PURPLE_INSTALLER"
        rm -f "$PAYLOAD_DIR/purple-os-backup.img.zst"
        log_info "With-backup ISO built successfully!"
    fi

    # Step 10: Build debug ISO
    # Same squashfs/initramfs, only grub.cfg differs: the boot menu every time
    # instead of behind the held P key.
    log_step "10/11: Building debug ISO..."

    DEBUG_ISO="$(variant_path "$ISO_STEM" debug)"

    # Save normal GRUB config and write debug version
    GRUB_CFG="$WORK_DIR/iso-new/boot/grub/grub.cfg"
    cp "$GRUB_CFG" "${GRUB_CFG}.normal"

    cat > "$GRUB_CFG" << 'GRUB_DEBUG'
# Purple Computer - DEBUG GRUB configuration: the boot menu on every boot.
source /boot/grub/purple-menu.cfg
GRUB_DEBUG

    prepend_router "$GRUB_CFG"

    build_installer_iso "$DEBUG_ISO" "PURPLE_DEBUG"
    log_info "Debug ISO built successfully!"

    # Restore normal GRUB config (for clean state)
    mv "${GRUB_CFG}.normal" "$GRUB_CFG"

    # Cleanup
    log_info "Cleaning up working directories..."
    rm -rf "$WORK_DIR/iso-mount" "$WORK_DIR/iso-new" "$WORK_DIR/initrd-work" "$WORK_DIR/new-initrd"
}

main "$@"
