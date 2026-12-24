#!/bin/bash
# PurpleOS Factory Installer
# Called from the parent menu's install option (parent_menu.py)
#
# This script:
# 1. Detects the internal disk (excluding USB/removable devices)
# 2. Wipes the partition table
# 3. Writes the pre-built golden image (purple-os.img.zst)
# 4. Sets up UEFI boot with multi-layer fallback strategy
# 5. Returns to caller (which handles reboot)

set -eo pipefail

PURPLE='\033[0;35m'
NC='\033[0m'

# Loud logging to console for debugging
log() {
    echo "[PURPLE] $1" >&2
    echo "[PURPLE] $1" >/dev/console 2>/dev/null || true
}
warn() {
    echo "[WARN] $1" >&2
    echo "[PURPLE WARN] $1" >/dev/console 2>/dev/null || true
}
error() {
    echo "[ERROR] $1" >&2
    echo "[PURPLE ERROR] $1" >/dev/console 2>/dev/null || true
    exit 1
}

# Deactivate active swap on the given disk (casper's 13swap activates any
# swap partition it finds, e.g. from an old dual-boot Linux install; active
# swap makes the kernel hold the old partition table, so the post-write
# rebuild fails with "Partition(s) ... are being used"). $2 overrides
# /proc/swaps for tests. Returns nonzero if any swapoff failed.
disable_swaps_on() {
    local disk="$1" swaps="${2:-/proc/swaps}" dev _ failed=""
    while read -r dev _; do
        case "$dev" in
            "$disk"|"$disk"[0-9]*|"${disk}p"[0-9]*)
                log "  Deactivating swap on $dev"
                swapoff "$dev" || failed="$failed $dev"
                ;;
        esac
    done <<< "$(cat "$swaps")"
    [ -z "$failed" ]
}

# Catch unexpected exits (e.g. pipeline failures from USB removal) and emit
# a tagged error so the UI can display it.
trap '_rc=$?; if [ $_rc -ne 0 ]; then echo "[ERROR] Install failed (exit code $_rc)" >&2; echo "[PURPLE ERROR] Install failed (exit code $_rc)" >/dev/console 2>/dev/null || true; fi' EXIT

# Golden image path - set by hook via PURPLE_PAYLOAD_DIR
GOLDEN_IMAGE="${PURPLE_PAYLOAD_DIR:-/purple}/purple-os.img.zst"
BACKUP_IMAGE="${GOLDEN_IMAGE%/*}/purple-os-backup.img.zst"
# Range size in bytes, then one sha256 per range of the compressed image.
MANIFEST="${GOLDEN_IMAGE}.manifest"
INSTALL_LOG=/tmp/purple-install.log
# An earlier install's saved work, copied here by --probe before the parent confirms.
KEEP_DIR=/run/purple-keep

# The compressed image is read into this tmpfs before the disk is touched.
# The "try everything" boot (purple.toram) may have made it already, with a
# copy inside that is checked like any other source.
STAGE_DIR=/run/purple-stage
STAGED_IMAGE=$STAGE_DIR/purple-os.img.zst
RANGE_TMP=/tmp/purple-range
# Share of the write's progress bar the read into memory takes.
STAGE_PV=15

# Mounts the tmpfs when there is room for the image plus 512MB to spare.
stage_ready() {
    mountpoint -q "$STAGE_DIR" && return 0
    local kb=$(( $(stat -c %s "$GOLDEN_IMAGE") / 1024 + 1024 ))
    [ "$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)" -ge $(( kb + 524288 )) ] || return 1
    mkdir -p "$STAGE_DIR" && mount -t tmpfs -o size=${kb}k tmpfs "$STAGE_DIR"
}

# Puts range $1 (sha256 line $2, $3 bytes) in $RANGE_TMP from the first
# remaining argument whose bytes match, and names it in $RANGE_SRC. Rounds a
# couple of seconds apart give a stick that drops out for a moment another try.
read_range() {
    local i=$1 want=$2 bytes=$3 try src
    shift 3
    for try in 1 2 3 4 5; do
        for src in "$@"; do
            if dd if="$src" of="$RANGE_TMP" bs="$bytes" skip="$i" count=1 iflag=fullblock status=none 2>/dev/null \
                && [ "$(sha256sum < "$RANGE_TMP")" = "$want" ]; then
                RANGE_SRC=$src
                return 0
            fi
        done
        [ "$try" -eq 5 ] || sleep 2
    done
    return 1
}

# Walks the manifest range by range. stage: fills $STAGED_IMAGE in place,
# reading the stick only for ranges the copy there lacks or has wrong;
# stream: prints the checked image for the write. Fails on a range no copy has.
image_ranges() {
    local mode=$1 bytes want i=0 n pct last=-1 srcs=("$GOLDEN_IMAGE" "$BACKUP_IMAGE")
    [ "$mode" = stage ] && srcs=("$STAGED_IMAGE" "${srcs[@]}")
    n=$(( $(wc -l < "$MANIFEST") - 1 ))
    {
        read -r bytes
        case "$bytes" in ''|*[!0-9]*)
            warn "Bad image manifest header"
            return 1 ;;
        esac
        while IFS= read -r want; do
            if ! read_range "$i" "$want" "$bytes" "${srcs[@]}"; then
                warn "Image range $i could not be read from any copy"
                rm -f "$RANGE_TMP"
                return 1
            fi
            [ "$RANGE_SRC" != "$BACKUP_IMAGE" ] || echo "[PURPLE-RETRY] range $i from the backup copy" >&2
            if [ "$mode" = stream ]; then
                cat "$RANGE_TMP" || return 1
            else
                [ "$RANGE_SRC" = "$STAGED_IMAGE" ] \
                    || dd if="$RANGE_TMP" of="$STAGED_IMAGE" bs="$bytes" seek="$i" conv=notrunc status=none \
                    || return 1
                pct=$(( (i + 1) * STAGE_PV / n ))
                [ "$pct" -eq "$last" ] || echo "[PURPLE-PV] $pct" >&2
                last=$pct
            fi
            i=$((i + 1))
        done
    } < "$MANIFEST"
    rm -f "$RANGE_TMP"
}

# Spawn emergency shell on tty2 (user can access with Alt+F2)
if [ "$1" != --probe ] && [ -c /dev/tty2 ]; then
    log "Emergency shell available on tty2 (Alt+F2)"
    setsid bash </dev/tty2 >/dev/tty2 2>&1 &
fi

# Display splash screen
show_splash() {
    clear
    echo ""
    echo -e "${PURPLE}=================================================${NC}"
    echo -e "${PURPLE}                                                 ${NC}"
    echo -e "${PURPLE}          Purple Computer Installer              ${NC}"
    echo -e "${PURPLE}                                                 ${NC}"
    echo -e "${PURPLE}=================================================${NC}"
    echo ""
    echo ""
}

# Find target disk (exclude USB/removable devices and the boot device)
find_target() {
    log "Detecting internal disk..."

    # In casper live environment, we need to identify and exclude the boot device
    local boot_dev=""

    # Method 1: Check /proc/cmdline for boot device hints from casper
    if grep -q "boot=casper" /proc/cmdline 2>/dev/null; then
        # Casper stores boot device info
        if [ -f /run/casper/rootfs.list ]; then
            log "  Found casper rootfs info"
        fi
    fi

    # Method 2: Find the device containing the live filesystem
    # The ISO volume is labeled PURPLE_INSTALLER
    local iso_dev=""
    iso_dev=$( (blkid -L PURPLE_INSTALLER || blkid -L PURPLE_DEBUG) 2>/dev/null || true)
    if [ -n "$iso_dev" ]; then
        # lsblk resolves partition to parent for every naming scheme (sda1, mmcblk0p1)
        boot_dev=$(lsblk -no pkname "$iso_dev" 2>/dev/null | head -1)
        [ -n "$boot_dev" ] || boot_dev=$(basename "$iso_dev")
        log "  Boot device (ISO): $boot_dev"
    fi

    # Iterate through all block devices
    for disk in /sys/block/*; do
        [ -d "$disk" ] || continue
        local name=$(basename "$disk")

        # Skip loop, ram, rom devices
        case "$name" in
            loop*|ram*|sr*|dm-*) continue ;;
        esac

        # Skip the boot device
        if [ "$name" = "$boot_dev" ]; then
            log "  Skipping $name (boot device)"
            continue
        fi

        # Skip removable devices
        if [ -f "$disk/removable" ] && [ "$(cat $disk/removable)" = "1" ]; then
            log "  Skipping $name (removable)"
            continue
        fi

        # Check transport - skip USB
        local transport=""
        if [ -f "$disk/device/transport" ]; then
            transport=$(cat "$disk/device/transport" 2>/dev/null || echo "")
        fi
        # Also check via udevadm for more reliable detection
        if [ -z "$transport" ]; then
            transport=$(udevadm info --query=property --name=/dev/$name 2>/dev/null | grep "^ID_BUS=" | cut -d= -f2 || echo "")
        fi

        if [ "$transport" = "usb" ]; then
            log "  Skipping $name (USB transport)"
            continue
        fi

        # This appears to be an internal disk
        log "  Found internal disk: $name"
        echo "$name"
        return 0
    done

    return 1
}

# Intel "RAID On" (RST) hides an NVMe drive behind the SATA controller; the
# ahci driver counts the drives it could not hand over.
remapped_nvme_count() {
    local f n=0
    for f in "${AHCI_SYSFS:-/sys/bus/pci/drivers/ahci}"/*/remapped_nvme; do
        [ -r "$f" ] && n=$((n + $(cat "$f")))
    done
    echo "$n"
}

# GRUB's `set name=value` files (purple-variants.cfg, purple-cmdline.cfg) as bash variables.
load_grub_vars() {
    eval "$(sed -n 's/^set \(purple_[a-z0-9_]*=\)/\1/p' "$@" 2>/dev/null)"
}

dmi_matches() {
    [[ "$(cat "${DMI_DIR:-/sys/class/dmi/id}/$1" 2>/dev/null)" =~ $2 ]]
}

# The markers get BIOS steps on screen (parent_menu.py); other vendors name the
# setting differently, so they get the support message.
no_target_error() {
    local n
    n=$(remapped_nvme_count)
    # A model whose setup has no AHCI choice: the Key's boot menu changes the
    # hidden setting on a BIOS version we know (guides/hidden-ahci-switch.md).
    # Its other choice, "Disabled", turns the controller off: no ahci device.
    load_grub_vars "${GRUB_VARIANTS:-/boot/grub/purple-variants.cfg}"
    if [ -n "${purple_ahci_switch_models:-}" ] && dmi_matches product_name "$purple_ahci_switch_models" \
        && { [ "$n" -gt 0 ] || ! compgen -G "${AHCI_SYSFS:-/sys/bus/pci/drivers/ahci}/*/remapped_nvme" >/dev/null; }; then
        ! dmi_matches bios_version "$purple_ahci_switch_bios" || echo "[PURPLE-AHCI-SWITCH]" >&2
        error "No target disk found: this model's BIOS setup has no AHCI choice (Intel RST, $n remapped NVMe)"
    fi
    [ "$n" -gt 0 ] || error "No target disk found. Is there an internal disk?"
    grep -qi '^Dell' "${DMI_DIR:-/sys/class/dmi/id}/sys_vendor" 2>/dev/null && echo "[PURPLE-DELL-RAID-ON]" >&2
    error "No target disk found: BIOS storage mode RAID On hides the internal drive (Intel RST, $n remapped NVMe)"
}

# Get disk size in human-readable format
get_disk_size() {
    local disk="$1"
    local size_bytes=$(cat /sys/block/$disk/size 2>/dev/null || echo 0)
    local size_gb=$((size_bytes * 512 / 1024 / 1024 / 1024))
    echo "${size_gb}GB"
}

part_prefix() {
    case "$1" in
        nvme*|mmcblk*) echo "/dev/${1}p" ;;
        *)             echo "/dev/${1}" ;;
    esac
}

# Copies an earlier Purple install's settings, Time Travel history, packs and name
# into $2 without writing to it. 0 = saved, 1 = no Purple there, 2 = Purple but unreadable.
save_old_purple() {
    local part="$1" keep="$2" mnt="${3:-/run/purple-old-root}" rc=0
    [ "$(blkid -o value -s LABEL "$part" 2>/dev/null)" = PURPLE_ROOT ] || return 1
    rm -rf "$keep"
    mkdir -p "$mnt" "$keep"
    mount -o ro "$part" "$mnt" 2>/dev/null || return 2
    if [ -d "$mnt/home/purple/.config/purple" ]; then
        cp -a "$mnt/home/purple/.config/purple" "$keep/config" 2>/dev/null || rc=2
    fi
    # ~/.purple holds installed packs (and, before Nov 2026, a name changed in the parent menu); its TTS cache regenerates.
    if [ -d "$mnt/home/purple/.purple" ]; then
        tar -C "$mnt/home/purple" --exclude=.purple/cache -cf - .purple 2>/dev/null \
            | tar -C "$keep" -xf - 2>/dev/null || rc=2
    fi
    if [ -f "$mnt/opt/purple/computer_name.txt" ]; then
        cp "$mnt/opt/purple/computer_name.txt" "$keep/" 2>/dev/null || rc=2
    fi
    cp "$mnt/etc/purple-version" "$keep/" 2>/dev/null || true
    umount "$mnt" 2>/dev/null || true
    [ "$rc" -eq 0 ] || rm -rf "$keep"
    return $rc
}

# Run by the parent menu before its confirm screen; prints what it found on stdout.
probe() {
    local target rc=0
    rm -rf "$KEEP_DIR"
    target=$(find_target) || exit 0
    save_old_purple "$(part_prefix "$target")2" "$KEEP_DIR" || rc=$?
    case $rc in
        0) local work=EMPTY
           [ -n "$(find "$KEEP_DIR/config" \( -path '*/saves/*.json' -o -path '*/timeline/*.jsonl*' \) -print -quit 2>/dev/null)" ] && work=FOUND
           echo "[PURPLE-$work] $(for f in config/computer_name.txt .purple/computer_name.txt computer_name.txt; do
               [ -s "$KEEP_DIR/$f" ] && { cat "$KEEP_DIR/$f"; break; }; done)" ;;
        2) echo "[PURPLE-FOUND-UNREADABLE]" ;;
    esac
    exit 0
}

# Copies $1 into the installed purple user's ~/$3 (default .config/purple). Only
# warns on failure: under set -e nothing here may stop the install.
carry_over() {
    local sub="${3:-.config/purple}" home=/mnt/root/home/purple
    if mkdir -p "$home/$sub" 2>/dev/null \
        && cp -a "$1" "$home/$sub/" 2>/dev/null \
        && chown -R 1000:1000 "$home/${sub%%/*}" 2>/dev/null; then
        log "  $2 carried over"
    else
        warn "Could not copy $2"
    fi
}

# root= for the installed kernel command line, shared by GRUB and the UKI.
root_arg() {
    if [ -n "$ROOT_UUID" ]; then echo "root=UUID=$ROOT_UUID"; else echo "root=LABEL=PURPLE_ROOT"; fi
}

# Layer 7 is for Macs: no Secure Boot to satisfy, and Apple's EFI reads the
# kernel through GRUB at well under 1 MB/s on 2009-2010 models while loading
# a PE itself is fast (it is how macOS boots). Everything else keeps shim +
# GRUB. See docs/plans/macbook5-slow-boot.md.
uki_wanted() {
    grep -qi '^Apple' /sys/class/dmi/id/sys_vendor 2>/dev/null || return 1
    [ "$(cat /sys/firmware/efi/fw_platform_size 2>/dev/null)" = "64" ] || return 1
    local sb=/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c
    if [ -f "$sb" ] && [ "$(od -An -tu1 -j4 -N1 "$sb" 2>/dev/null | tr -d ' ')" = "1" ]; then
        return 1
    fi
    command -v ukify >/dev/null 2>&1
}

# Kernel, initrd and command line in one EFI binary the firmware loads itself.
# Same kernel choice as purple-router.cfg: both read purple-variants.cfg.
build_uki() {
    local out="$1" variant="" args="" product
    load_grub_vars /boot/grub/purple-variants.cfg /boot/grub/purple-cmdline.cfg
    product=$(cat /sys/class/dmi/id/product_name 2>/dev/null)
    if [[ "$product" =~ $purple_t2_models ]] && [ -f /boot/vmlinuz-t2 ]; then
        variant=-t2
        args="$purple_t2_args"
    elif [[ "$product" =~ $purple_c2mac_models ]]; then
        args="$purple_c2mac_args"
    fi
    ukify build --stub /usr/lib/systemd/boot/efi/linuxx64.efi.stub \
        --linux "/boot/vmlinuz$variant" --initrd "/boot/initrd.img$variant" \
        --cmdline "${args:+$args }$(root_arg) $purple_cmdline" --output "$out" >/tmp/purple-uki.log 2>&1
}

# NVRAM entry LABEL -> LOADER on the target's ESP; prints its Boot#### number.
nvram_entry() {
    efibootmgr -c -d "/dev/$TARGET" -p 1 -L "$1" -l "$2" >/dev/null 2>&1 || return 1
    efibootmgr 2>/dev/null | grep -E "^Boot[0-9A-Fa-f]{4}\*? $1([[:space:]]|\$)" | head -1 | cut -c5-8
}

# Main installation routine
main() {
    # Everything on stderr also goes to a file: purple-diag-collect puts it in
    # the stick's PURPLE-LOG, and it is copied into the installed system.
    exec 2> >(tee -a "$INSTALL_LOG" >&2)
    show_splash

    log "Purple Computer Factory Installer"
    log "=================================="
    log ""

    # Test mode: simulate a realistic install that fails (purple.failinstall=1)
    # Exercises the progress UI, error screen, and diagnostics collection
    # without touching any disk. Boot the debug ISO's "test install failure" entry.
    if grep -q 'purple\.failinstall=1' /proc/cmdline 2>/dev/null; then
        log "TEST MODE: simulating install failure"
        log "Detecting internal disk..."
        sleep 1
        log "  Found internal disk: test0 (fake)"
        log "Target disk: /dev/test0 (128GB)"
        sleep 1
        log "Writing Purple Computer to disk..."
        log "  Source: /cdrom/purple/purple-os.img.zst"
        log "  Target: /dev/test0"
        for pct in 0 20 40 60 80 100; do
            sleep 1
            echo "[PURPLE-PV] $pct" >&2
        done
        sleep 1
        log "Reloading partition table..."
        log "Verifying disk write (this takes a few minutes)..."
        for pct in 0 50 100; do
            sleep 1
            echo "[PURPLE-PV2] $pct" >&2
        done
        log "Disk verification passed (SHA256 match)"
        log "Waiting for partition devices..."
        for attempt in 1 2 3 4 5 6; do
            log "  Waiting for /dev/test0p1 (attempt $attempt/6)..."
            sleep 1
        done
        warn "Partition devices did not appear."
        warn "  lsblk output:"
        warn "    test0  128G  disk"
        warn "  /proc/partitions:"
        warn "    (no partitions found)"
        error "Partition devices did not appear after writing disk image. The install may have failed."
    fi

    # Find target disk
    TARGET=$(find_target) || no_target_error

    TARGET_SIZE=$(get_disk_size "$TARGET")
    log "Target disk: /dev/$TARGET ($TARGET_SIZE)"

    # Safety check: Verify device exists and is a block device
    if [ ! -b "/dev/$TARGET" ]; then
        error "Device /dev/$TARGET is not a valid block device"
    fi

    # Check minimum disk size (need at least 16GB for golden image)
    local size_bytes=$(cat /sys/block/$TARGET/size 2>/dev/null || echo 0)
    local size_gb=$((size_bytes * 512 / 1024 / 1024 / 1024))
    if [ "$size_gb" -lt 16 ]; then
        error "Disk too small: ${size_gb}GB (minimum 16GB required)"
    fi

    log ""
    log "WARNING: This will ERASE ALL DATA on /dev/$TARGET"
    log ""
    sleep 3

    # Verify golden image exists
    if [ ! -f "$GOLDEN_IMAGE" ]; then
        error "Golden image not found: $GOLDEN_IMAGE"
    fi

    PART_PREFIX=$(part_prefix "$TARGET")

    log "Writing Purple Computer to disk..."
    log "  Source: $GOLDEN_IMAGE"
    log "  Target: /dev/$TARGET"
    log "  This takes 2 to 10 minutes, depending on the computer..."
    log ""

    # ======================================================================
    # READ THE IMAGE BEFORE TOUCHING THE DISK
    # Every range of the compressed image is read from the stick into RAM and
    # matched against its manifest hash before the disk is wiped, so a stick
    # this laptop cannot read leaves the computer as it was. A range that
    # fails comes from the backup copy on with-backup ISOs (cheap flash decays
    # in storage and transit; seen in the field), and is retried for a stick
    # that drops out for a moment. Without the RAM, the same checked ranges
    # stream into the write, as they always did. No manifest (the i386
    # payload): the image streams straight in and zstd's checksums catch damage.
    # ======================================================================
    WRITE_SRC="$GOLDEN_IMAGE" PV_FROM=0
    if [ -f "$MANIFEST" ]; then
        WRITE_SRC=ranges
        if stage_ready; then
            log "Reading the image into memory first..."
            if ! image_ranges stage; then
                # The friendly wording lives in parent_menu.py, keyed off this marker.
                echo "[PURPLE-CORRUPT-KEY]" >&2
                error "This Purple Key could not be read. Nothing on this computer was changed."
            fi
            WRITE_SRC="$STAGED_IMAGE" PV_FROM=$STAGE_PV
        else
            log "Not enough free memory to read the image first; writing it as it is read"
        fi
    fi

    # ======================================================================
    # PRE-WRITE CLEANUP
    # Clear old partition state so the kernel doesn't hold stale references.
    # Without this, blockdev --rereadpt fails with EBUSY after dd because
    # the kernel thinks old partitions (e.g. macOS APFS) are still in use.
    # ======================================================================
    log "Preparing disk..."

    disable_swaps_on "/dev/$TARGET" || error "Could not deactivate swap on /dev/$TARGET"

    # Unmount any existing partitions on the target disk
    for part in $(lsblk -ln -o NAME "/dev/$TARGET" 2>/dev/null | tail -n +2); do
        umount "/dev/$part" 2>/dev/null || true
    done

    # Wipe filesystem signatures (APFS, HFS+, ext4, etc.) so the kernel
    # releases old partition references. wipefs calls BLKRRPART internally,
    # which clears the kernel's partition table cache for this disk.
    # (Note: dmsetup-based APFS/LVM cleanup is intentionally not done here.
    # libdevmapper in the live environment is version-mismatched with the
    # kernel and silently fails. The post-write GPT rebuild and wipefs
    # together cover the cases that mattered.)
    wipefs -a "/dev/$TARGET" 2>/dev/null || true

    # Let udev finish processing the wipe before we start writing
    udevadm settle --timeout=5 2>/dev/null || true

    # ======================================================================
    # WRITE GOLDEN IMAGE
    # ======================================================================
    # Decompress and write, teeing the decompressed stream to sha256sum so we
    # can verify the disk contents afterwards without decompressing again.
    # The tee sends the same bytes to both dd (disk write) and sha256sum (checksum).
    WRITE_SHA256_FILE="/tmp/purple-write-sha256"
    WRITE_SIZE_FILE="/tmp/purple-write-size"
    HAVE_PV=""
    if command -v pv >/dev/null 2>&1; then
        HAVE_PV=1
        if [ -f "${GOLDEN_IMAGE}.size" ] && [ -s "${GOLDEN_IMAGE}.size" ]; then
            IMAGE_SIZE=$(tr -dc '0-9' < "${GOLDEN_IMAGE}.size")
        fi
        [ -n "$IMAGE_SIZE" ] || IMAGE_SIZE=$(zstd -l "$GOLDEN_IMAGE" 2>/dev/null | tail -1 | awk '{print $5}')
        [ -n "$IMAGE_SIZE" ] || IMAGE_SIZE=$((8192*1024*1024))
    fi

    # Progress stage: pv reports byte progress for the UI, after the share the
    # read into memory took; cat passes through when pv is missing.
    PROGRESS_CMD=(cat)
    [ -n "$HAVE_PV" ] && PROGRESS_CMD=(pv -n -s "$IMAGE_SIZE")

    write_image() {
        rm -f "$WRITE_SHA256_FILE" "$WRITE_SIZE_FILE"
        zstd -dc "$1" \
            | tee >(sha256sum | awk '{print $1}' > "$WRITE_SHA256_FILE") \
            | tee >(wc -c > "$WRITE_SIZE_FILE") \
            | "${PROGRESS_CMD[@]}" 2> >(while read p; do case "$p" in ''|*[!0-9]*) continue ;; esac; echo "[PURPLE-PV] $(( PV_FROM + p * (100 - PV_FROM) / 100 ))" >&2; done) \
            | dd of=/dev/$TARGET bs=4M conv=fsync
        local ps=("${PIPESTATUS[@]}") s rc=0
        ZSTD_RC=${ps[0]}
        DD_RC=${ps[${#ps[@]}-1]}
        for s in "${ps[@]}"; do [ "$s" -ne 0 ] && rc=1; done
        return $rc
    }

    if [ "$WRITE_SRC" = ranges ]; then
        write_image <(image_ranges stream) && WROTE_OK=true || WROTE_OK=false
    else
        write_image "$WRITE_SRC" && WROTE_OK=true || WROTE_OK=false
    fi
    if [ "$WROTE_OK" != "true" ]; then
        # dd failing means the disk rejected writes; a SIGPIPE'd zstd upstream
        # of a dead dd is not evidence of a bad copy, so check dd first.
        if [ "${DD_RC:-1}" -ne 0 ]; then
            error "Could not write to this computer's internal disk."
        fi
        echo "[PURPLE-CORRUPT-KEY]" >&2
        error "The image on this Purple Key failed its integrity check (zstd exit ${ZSTD_RC})."
    fi
    umount "$STAGE_DIR" 2>/dev/null || true

    # ======================================================================
    # POST-WRITE VERIFICATION
    # ======================================================================
    log "Reloading partition table..."
    sync

    if [ -f "$WRITE_SHA256_FILE" ] && [ -s "$WRITE_SHA256_FILE" ] && [ -f "$WRITE_SIZE_FILE" ] && [ -s "$WRITE_SIZE_FILE" ]; then
        WRITE_SHA256=$(cat "$WRITE_SHA256_FILE")
        WRITE_SIZE=$(cat "$WRITE_SIZE_FILE" | tr -d ' ')
        log "Verifying disk write of $WRITE_SIZE bytes (this takes a few minutes)..."

        # Flush hardware write caches before reading back
        blockdev --flushbufs /dev/$TARGET 2>/dev/null || true
        hdparm -F /dev/$TARGET 2>/dev/null || true
        sleep 5

        # Drop page cache, then read back with O_DIRECT
        echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true
        if command -v pv >/dev/null 2>&1; then
            DISK_SHA256=$(dd if=/dev/$TARGET bs=4M count="$WRITE_SIZE" iflag=direct,count_bytes status=none 2>/dev/null \
                | pv -n -s "$WRITE_SIZE" 2> >(while read p; do echo "[PURPLE-PV2] $p" >&2; done) \
                | sha256sum | awk '{print $1}')
        else
            DISK_SHA256=$(dd if=/dev/$TARGET bs=4M count="$WRITE_SIZE" iflag=direct,count_bytes status=none 2>/dev/null | sha256sum | awk '{print $1}')
        fi

        if [ "$WRITE_SHA256" = "$DISK_SHA256" ]; then
            log "Disk verification passed (SHA256 match)"
        else
            warn "Disk verification: SHA256 mismatch"
            warn "  Expected: $WRITE_SHA256"
            warn "  Got:      $DISK_SHA256"
            error "Disk write verification failed. The installation may be corrupt."
        fi
        rm -f "$WRITE_SHA256_FILE" "$WRITE_SIZE_FILE"
    else
        warn "Could not capture write checksum, skipping verification"
    fi

    # ======================================================================
    # REBUILD PARTITION TABLE
    # The golden image's GPT was written assuming 512-byte logical sectors.
    # On drives with non-512B logical sectors (e.g. Apple NVMe in MacBook
    # 2016/2017 TouchBar models, which use 4096B sectors), the kernel can't
    # find the GPT header at LBA 1 and partprobe fails. The filesystem data
    # was written at correct *byte* offsets via dd, so only the GPT metadata
    # needs to be rewritten for the actual sector size.
    #
    # We do this unconditionally on every install (one code path = robust):
    #   - On 512B drives: effectively re-asserts the same layout (cheap).
    #   - On 4K drives: writes a valid GPT for the actual sector size.
    #   - On any drive larger than the golden image: places the backup GPT
    #     header at the real end of the disk (instead of mid-disk where the
    #     image left it) and extends root to span the full drive.
    #
    # ESP and root byte offsets MUST match 00-build-golden-image.sh exactly:
    #   p1 ESP       fat32       1MiB    - 513MiB        (from golden image)
    #   p2 root      ext4        513MiB  - (end - 2MiB)  (from golden image, grown by resize2fs)
    #   p3 bios_grub (unformat)  last 2MiB               (NEW, populated by grub-install)
    #
    # The bios_grub partition lives in the post-image zero region on disk (golden
    # image data ends well before the 2MiB end region on any target disk we support).
    # It is written by `grub-install --target=i386-pc` during Layer 6 below.
    # Placing it last avoids shifting p1/p2 numbering or changing golden image layout.
    # ======================================================================
    SECTOR_SIZE=$(cat /sys/block/$TARGET/queue/logical_block_size 2>/dev/null || echo 512)
    PHYS_SECTOR_SIZE=$(cat /sys/block/$TARGET/queue/physical_block_size 2>/dev/null || echo 512)
    log "Disk sector size: logical=${SECTOR_SIZE}B physical=${PHYS_SECTOR_SIZE}B"

    log "Rebuilding partition table for this disk..."
    parted -s "/dev/$TARGET" mklabel gpt
    parted -s "/dev/$TARGET" mkpart ESP fat32 1MiB 513MiB
    parted -s "/dev/$TARGET" set 1 esp on
    # `--` stops parted's option parsing so `-2MiB` is treated as a negative
    # end offset (from end of disk) instead of getopt flags `-2 -M -i -B`.
    parted -s "/dev/$TARGET" -- mkpart primary ext4 513MiB -2MiB
    parted -s "/dev/$TARGET" -- mkpart primary -2MiB 100%
    parted -s "/dev/$TARGET" set 3 bios_grub on
    sync

    # ======================================================================
    # PARTITION DETECTION
    # Uses partprobe (BLKPG ioctl) which adds partitions individually and
    # succeeds even when udev briefly holds a different partition open.
    # blockdev --rereadpt uses BLKRRPART which fails if ANY partition is
    # held open. This is what Ubuntu Curtin and Calamares do.
    # ======================================================================
    log "Waiting for partition devices..."
    udevadm settle --timeout=5 2>/dev/null || true

    PROBE_PART="${PART_PREFIX}1"
    PARTITION_FOUND=false
    PARTPROBE_STDERR=""

    for attempt in $(seq 1 20); do
        # Capture partprobe stderr so we can report it on final failure.
        PARTPROBE_STDERR=$(partprobe "/dev/$TARGET" 2>&1 >/dev/null) || true

        # Brief pause for kernel to create device nodes, then let udev settle
        sleep 0.2
        udevadm trigger --subsystem-match=block 2>/dev/null || true
        udevadm settle --timeout=5 2>/dev/null || true

        if [ -b "$PROBE_PART" ]; then
            PARTITION_FOUND=true
            break
        fi
        log "  Waiting for $PROBE_PART (attempt $attempt/20)..."
        sleep 1
    done

    if [ "$PARTITION_FOUND" != "true" ]; then
        warn "Partition devices did not appear."
        warn "  sector size: logical=${SECTOR_SIZE}B physical=${PHYS_SECTOR_SIZE}B"
        warn "  lsblk output:"
        lsblk "/dev/$TARGET" 2>&1 | while read -r line; do warn "    $line"; done
        warn "  /proc/partitions:"
        grep "$TARGET" /proc/partitions 2>/dev/null | while read -r line; do warn "    $line"; done
        if [ -n "$PARTPROBE_STDERR" ]; then
            warn "  last partprobe stderr:"
            echo "$PARTPROBE_STDERR" | while read -r line; do warn "    $line"; done
        fi
        error "Partition devices did not appear after writing disk image. The install may have failed."
    fi

    log "Partitions ready."

    # ======================================================================
    # GROW ROOT FILESYSTEM TO FILL PARTITION
    # The golden image's ext4 was sized to the image, not the target disk.
    # After the GPT rebuild above, the root partition spans 513MiB to 2MiB
    # before end of disk (last 2MiB is the bios_grub partition), but the
    # filesystem inside is still at image size. resize2fs
    # extends it to fill the partition. e2fsck -fy is required by resize2fs
    # before an offline grow; -y is safe because we just verified the dd
    # write byte-for-byte. resize2fs -f skips its own "checked since last
    # mount" test: e2fsck stamps the check with the machine's clock, and a
    # clock behind the image build date (dead CMOS battery) makes that
    # stamp older than the build's mount, so resize2fs refused and the
    # install silently kept the 8GB image size.
    # ======================================================================
    ROOT_PART_TMP="${PART_PREFIX}2"
    log "Checking root filesystem..."
    e2fsck -fy "$ROOT_PART_TMP" || warn "e2fsck reported issues (continuing)"
    log "Growing root filesystem to fill disk..."
    resize2fs -f "$ROOT_PART_TMP" || warn "resize2fs failed (install will use golden-image size)"

    # The image's EFI partition is FAT with 512B sectors, which Linux can't mount on a
    # 4096B-sector drive (UFS, Apple NVMe) and firmware may not read: remake it natively.
    if [ "$SECTOR_SIZE" != 512 ]; then
        log "Remaking the EFI partition for ${SECTOR_SIZE}B sectors..."
        ESP_COPY=$(mktemp -d); mkdir -p /mnt/efi
        mount -o loop,ro "${PART_PREFIX}1" /mnt/efi && cp -r /mnt/efi/. "$ESP_COPY/" && umount /mnt/efi \
            && mkfs.vfat -F32 -S "$SECTOR_SIZE" -n PURPLE_EFI "${PART_PREFIX}1" >/dev/null \
            && mount "${PART_PREFIX}1" /mnt/efi && cp -r "$ESP_COPY/." /mnt/efi/ && umount /mnt/efi \
            || warn "Could not remake the EFI partition for ${SECTOR_SIZE}B sectors"
        rm -rf "$ESP_COPY"
    fi

    # ==========================================================================
    # HYBRID BOOT SETUP (UEFI + BIOS) - See guides/nvram-boot-entry.md
    # ==========================================================================
    # UEFI chain: shim (Microsoft-signed) → GRUB (Canonical-signed) → kernel
    # BIOS chain: MBR boot.img → core.img (in bios_grub partition) → grub.cfg → kernel
    #
    # UEFI paths for hardware compatibility:
    # 1. /EFI/BOOT/BOOTX64.EFI (shim) + grubx64.efi - UEFI spec fallback
    # 2. /EFI/Microsoft/Boot/bootmgfw.efi (shim) + grubx64.efi - Surface, HP
    # 3. /EFI/purple/shimx64.efi + grubx64.efi - vendor path for NVRAM entry
    # 4. NVRAM Boot#### entries - bonus for compliant firmware
    # 5. purple-cmdline.cfg root=UUID rewrite (sourced by both grub.cfg copies)
    # 6. BIOS MBR + core.img in bios_grub partition - legacy/CSM firmware path
    # 7. Macs: UKI at /EFI/purple/purple.efi booted directly by the firmware
    #    (first NVRAM entry); shim + GRUB stays as the fallback entry
    # ==========================================================================

    log "Setting up boot (UEFI + BIOS)..."

    # Partition device names (PART_PREFIX set earlier during pre-write cleanup)
    EFI_PART="${PART_PREFIX}1"
    ROOT_PART="${PART_PREFIX}2"

    # Get root UUID for deterministic boot (critical fix for multi-disk systems)
    ROOT_UUID=$(blkid -s UUID -o value "$ROOT_PART" 2>/dev/null || true)
    if [ -n "$ROOT_UUID" ]; then
        log "  Root UUID: $ROOT_UUID"
    else
        warn "  Could not get root UUID, falling back to label-based boot"
    fi

    if [ -b "$EFI_PART" ]; then
        mkdir -p /mnt/efi /mnt/root
        if mount "$EFI_PART" /mnt/efi; then

            # Layer 1: Standard fallback path (already in golden image)
            # shim (BOOTX64.EFI) loads grubx64.efi from same directory.
            # The i386 image carries only BOOTIA32.EFI: layers 2-4 are x64
            # paths, so it gets layer 1 and 5 alone.
            HAVE_X64=0
            if [ -f /mnt/efi/EFI/BOOT/BOOTX64.EFI ] && [ -f /mnt/efi/EFI/BOOT/grubx64.efi ]; then
                HAVE_X64=1
                log "  Layer 1: /EFI/BOOT/ shim + GRUB present"
            elif [ -f /mnt/efi/EFI/BOOT/BOOTIA32.EFI ]; then
                log "  Layer 1: /EFI/BOOT/ 32-bit GRUB present (i386 image)"
            else
                error "Boot files missing from the EFI partition (bad image?)"
            fi

            if [ "$HAVE_X64" -eq 1 ]; then
                # Layer 2: Vendor path for NVRAM entry (shim + GRUB + MOK Manager)
                mkdir -p /mnt/efi/EFI/purple
                cp /mnt/efi/EFI/BOOT/BOOTX64.EFI /mnt/efi/EFI/purple/shimx64.efi
                cp /mnt/efi/EFI/BOOT/grubx64.efi /mnt/efi/EFI/purple/grubx64.efi
                cp /mnt/efi/EFI/BOOT/mmx64.efi /mnt/efi/EFI/purple/mmx64.efi 2>/dev/null || true
                log "  Layer 2: /EFI/purple/ shim + GRUB"

                # Layer 3: Microsoft path (Surface, HP need this)
                # shim as bootmgfw.efi + grubx64.efi in same directory
                WINDOWS_DETECTED=0
                if [ -f /mnt/efi/EFI/Microsoft/Boot/bootmgfw.efi ]; then
                    MS_SIZE=$(stat -c%s /mnt/efi/EFI/Microsoft/Boot/bootmgfw.efi 2>/dev/null || echo 0)
                    # Windows bootmgfw.efi is ~1.5-2.5MB, our shim is smaller (~1.2MB)
                    if [ "$MS_SIZE" -gt 1500000 ] && [ "$MS_SIZE" -lt 2800000 ]; then
                        log "  Layer 3: Windows detected, preserving bootmgfw.efi"
                        WINDOWS_DETECTED=1
                    fi
                fi
                if [ "$WINDOWS_DETECTED" -eq 0 ]; then
                    mkdir -p /mnt/efi/EFI/Microsoft/Boot
                    cp /mnt/efi/EFI/BOOT/BOOTX64.EFI /mnt/efi/EFI/Microsoft/Boot/bootmgfw.efi
                    cp /mnt/efi/EFI/BOOT/grubx64.efi /mnt/efi/EFI/Microsoft/Boot/grubx64.efi
                    cp /mnt/efi/EFI/BOOT/mmx64.efi /mnt/efi/EFI/Microsoft/Boot/mmx64.efi 2>/dev/null || true
                    log "  Layer 3: /EFI/Microsoft/Boot/ shim + GRUB"
                fi
            fi

            # Layer 7: Macs boot the kernel directly; a failed build just
            # leaves the GRUB path.
            UKI_LOADER=""
            if [ "$HAVE_X64" -eq 1 ] && uki_wanted; then
                if build_uki /mnt/efi/EFI/purple/purple.efi; then
                    UKI_LOADER='\EFI\purple\purple.efi'
                    log "  Layer 7: UKI built ($(stat -c%s /mnt/efi/EFI/purple/purple.efi) bytes)"
                else
                    warn "  Layer 7: UKI build failed (GRUB path still boots):"
                    while IFS= read -r ln; do warn "    $ln"; done < /tmp/purple-uki.log
                    rm -f /mnt/efi/EFI/purple/purple.efi
                fi
            fi

            # Layer 4: NVRAM entries, UKI first when there is one, then shim.
            # efibootmgr -c already prepends to BootOrder; re-asserting the
            # order covers firmware that appends instead.
            if [ "$HAVE_X64" -eq 1 ] && command -v efibootmgr >/dev/null 2>&1; then
                for bootnum in $(efibootmgr 2>/dev/null | grep -i "PurpleOS" | grep -oE "Boot[0-9A-Fa-f]+" | sed 's/Boot//' || true); do
                    efibootmgr -b "$bootnum" -B 2>/dev/null || true
                done
                PURPLE_NUMS=()
                GRUB_LABEL="PurpleOS"
                if [ -n "$UKI_LOADER" ]; then
                    num=$(nvram_entry "PurpleOS" "$UKI_LOADER") && PURPLE_NUMS+=("$num")
                    GRUB_LABEL="PurpleOS Fallback"
                fi
                num=$(nvram_entry "$GRUB_LABEL" '\EFI\purple\shimx64.efi') && PURPLE_NUMS+=("$num")
                if [ "${#PURPLE_NUMS[@]}" -gt 0 ]; then
                    NEW_ORDER=$(IFS=,; echo "${PURPLE_NUMS[*]}")
                    for entry in $(efibootmgr 2>/dev/null | sed -n 's/^BootOrder: //p' | tr ',' ' '); do
                        case ",$NEW_ORDER," in *",$entry,"*) ;; *) NEW_ORDER="$NEW_ORDER,$entry" ;; esac
                    done
                    efibootmgr -o "$NEW_ORDER" 2>/dev/null || true
                    log "  Layer 4: NVRAM boot order $NEW_ORDER${UKI_LOADER:+ (UKI first)}"
                else
                    log "  Layer 4: NVRAM entry failed (fallback paths will work)"
                fi
            fi

            umount /mnt/efi 2>/dev/null || true
        else
            warn "Could not mount EFI partition"
        fi

        if mount "$ROOT_PART" /mnt/root 2>/dev/null; then
            # Persist the parent-supplied computer name (optional, shown in title bar).
            # Trim whitespace and cap at 24 chars so the title bar doesn't overflow.
            if [ -n "$PURPLE_COMPUTER_NAME" ]; then
                TRIMMED_NAME=$(echo -n "$PURPLE_COMPUTER_NAME" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' | cut -c1-24)
                if [ -n "$TRIMMED_NAME" ]; then
                    mkdir -p /mnt/root/opt/purple
                    if printf '%s' "$TRIMMED_NAME" > /mnt/root/opt/purple/computer_name.txt 2>/dev/null; then
                        log "  Computer name set: $TRIMMED_NAME"
                    else
                        warn "Could not write computer name file"
                    fi
                fi
            fi

            # Record that audio worked during the live session. The first
            # installed boot uses this to tell a warm-reboot codec wedge
            # (fixable by a power off) apart from hardware that never had
            # sound. Consumed by purplecomputer/rooms/sleep_screen.py.
            if [ "$PURPLE_LIVE_AUDIO_OK" = "1" ]; then
                mkdir -p /mnt/root/var/log/purple
                if touch /mnt/root/var/log/purple/audio-worked-in-live 2>/dev/null; then
                    log "  Live audio marker written"
                else
                    warn "Could not write live audio marker"
                fi
            fi

            # A reinstall the parent chose to keep brings back the earlier
            # install's settings, Time Travel history and packs, plus the saves made
            # on the Purple Key. Otherwise the live session comes over whole
            # (settings, so first boot doesn't chime again, history and saves).
            if [ -n "$PURPLE_KEEP_DIR" ] && [ -d "$PURPLE_KEEP_DIR/config" ]; then
                carry_over "$PURPLE_KEEP_DIR/config/." "Earlier install's settings and history"
                if [ -d "$PURPLE_KEEP_DIR/.purple" ]; then
                    carry_over "$PURPLE_KEEP_DIR/.purple/." "Earlier install's packs" .purple
                fi
                if [ -n "$PURPLE_LIVE_CONFIG" ] && [ -d "$PURPLE_LIVE_CONFIG/saves" ]; then
                    carry_over "$PURPLE_LIVE_CONFIG/saves" "Saved work from the Purple Key"
                fi
                # The name typed at install wins over the earlier one, which may sit in either place.
                rm -f /mnt/root/home/purple/.purple/computer_name.txt /mnt/root/home/purple/.config/purple/computer_name.txt
                if [ -n "$PURPLE_LIVE_CONFIG" ] && [ -f "$PURPLE_LIVE_CONFIG/computer_name.txt" ]; then
                    carry_over "$PURPLE_LIVE_CONFIG/computer_name.txt" "Computer name"
                fi
            elif [ -n "$PURPLE_LIVE_CONFIG" ] && [ -d "$PURPLE_LIVE_CONFIG" ]; then
                carry_over "$PURPLE_LIVE_CONFIG/." "Live settings, history and saves"
            elif [ -n "$PURPLE_LIVE_SETTINGS" ] && [ -f "$PURPLE_LIVE_SETTINGS" ]; then
                carry_over "$PURPLE_LIVE_SETTINGS" "Live settings"
            fi

            # Layer 5: pin the kernel command line to this partition's UUID
            if [ -f /mnt/root/boot/grub/purple-cmdline.cfg ]; then
                sed -i "s|root=LABEL=PURPLE_ROOT|$(root_arg)|" /mnt/root/boot/grub/purple-cmdline.cfg
                log "  Layer 5: kernel command line uses $(root_arg)"
            fi

            # Layer 6: BIOS boot (MBR + core.img in the bios_grub partition).
            # Lets legacy/CSM firmwares boot Purple directly from "Internal HDD"
            # without the user needing F12 → UEFI, or a BIOS setting change.
            # No regression for UEFI machines: MBR boot code is ignored when
            # firmware is in UEFI mode. grub-install auto-detects the bios_grub
            # partition on the GPT disk and writes core.img there.
            # Persist the Layer 6 outcome to /var/log/purple/grub-bios-install.log
            # on the installed system so blinking-cursor-in-Legacy regressions are
            # diagnosable after the fact without re-running install.
            mkdir -p /mnt/root/var/log/purple
            PERSIST_LOG="/mnt/root/var/log/purple/grub-bios-install.log"
            {
                echo "=== Layer 6 BIOS grub-install attempt ==="
                echo "Date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
                echo "Target disk: /dev/$TARGET"
                echo "grub-install available: $(command -v grub-install || echo NO)"
                echo ""
            } > "$PERSIST_LOG"

            if command -v grub-install >/dev/null 2>&1; then
                GRUB_RC=0
                grub-install --target=i386-pc \
                             --boot-directory=/mnt/root/boot \
                             --no-floppy \
                             --recheck \
                             "/dev/$TARGET" >/tmp/grub-bios.log 2>&1 || GRUB_RC=$?
                if [ "$GRUB_RC" -eq 0 ]; then
                    log "  Layer 6: BIOS boot installed (MBR + core.img)"
                    echo "RESULT: success" >> "$PERSIST_LOG"
                else
                    warn "  Layer 6: BIOS grub-install failed (exit $GRUB_RC; UEFI still works):"
                    while IFS= read -r ln; do warn "    $ln"; done < /tmp/grub-bios.log
                    echo "RESULT: failed (exit $GRUB_RC)" >> "$PERSIST_LOG"
                fi
                echo "" >> "$PERSIST_LOG"
                echo "--- grub-install output ---" >> "$PERSIST_LOG"
                cat /tmp/grub-bios.log >> "$PERSIST_LOG" 2>/dev/null || true
            else
                warn "  Layer 6: grub-install not available; legacy BIOS boot disabled"
                echo "RESULT: skipped (grub-install not in live env — golden image missing grub-common/grub-pc-bin)" >> "$PERSIST_LOG"
            fi

            cp "$INSTALL_LOG" /mnt/root/var/log/purple/install.log 2>/dev/null || true
            umount /mnt/root 2>/dev/null || true
        else
            warn "Could not mount root partition for Layer 5/6"
        fi

        rmdir /mnt/efi /mnt/root 2>/dev/null || true
        log "Boot setup complete (UEFI + BIOS)"
    else
        error "EFI partition not found at $EFI_PART. Cannot set up boot."
    fi

    log ""
    log "============================================"
    log "Installation complete!"
    log "============================================"

    # Prep for reboot while still running as root with USB present.
    # Python cannot do these without sudo.
    touch /run/casper-no-prompt

    # Normally staged at boot; with --wait it shows a message, waits for
    # Enter, then reboots, and is the only thing that works after USB removal.
    if /usr/local/bin/purple-stage-reboot; then
        log "Reboot binary ready"
    fi

    # purple-reboot skips shutdown, so stopping the stick log here is what
    # writes its final report (with the end of this log) to PURPLE-LOG.
    systemctl stop purple-stick-log.service 2>/dev/null || true

    # Sentinel last - Python polls for this to know install is done.
    touch /run/purple-install-complete

    exit 0
}

if [ "$1" = --probe ]; then probe; else main "$@"; fi
