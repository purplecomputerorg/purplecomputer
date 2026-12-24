#!/usr/bin/env bash
# The hidden AHCI switch in QEMU (guides/hidden-ahci-switch.md): which faked
# laptops get the boot menu entry, and what purple-setvar.efi does to a firmware
# variable under OVMF. No ISO build needed. GNUEFI is the gnu-efi prefix.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
for cmd in grub-mkrescue qemu-system-x86_64; do
    command -v "$cmd" >/dev/null || { echo "ERROR: $cmd not installed" >&2; exit 1; }
done
FW="$(dirname "$(readlink -f "$(command -v qemu-system-x86_64)")")/../share/qemu"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
FAILED=0
check() {
    if [ "$2" = "$3" ]; then echo "ok    $1 -> $2"; else echo "FAIL  $1 -> ${2:-no output} (expected $3)"; FAILED=1; fi
}

# 1. The menu entry is offered only on the listed model and BIOS versions.
mkdir -p "$WORK/iso/boot/grub"
cp "$REPO/config/grub/purple-variants.cfg" "$REPO/config/grub/purple-ahci-switch.cfg" "$WORK/iso/boot/grub/"
echo 'serial; terminal_output serial; source /boot/grub/purple-ahci-switch.cfg; echo "SWITCH=[$purple_ahci_switch]"; halt' \
    > "$WORK/iso/boot/grub/grub.cfg"
grub-mkrescue -o "$WORK/menu.iso" "$WORK/iso" >/dev/null 2>&1
offered() {
    local expect="$1" product="$2" bios="$3"
    check "$product, BIOS $bios" "$(timeout 30 qemu-system-x86_64 -m 256 -cdrom "$WORK/menu.iso" -display none \
        -serial stdio -smbios "type=1,product=$product" -smbios "type=0,version=$bios" </dev/null 2>/dev/null \
        | tr -d '\r' | grep -o 'SWITCH=\[[^]]*\]' | head -1 || true)" "SWITCH=[$expect]"
}
offered 1  "Inspiron 7490" 1.25.0
offered 1  "Inspiron 7490" 1.6.0
offered "" "Inspiron 7490" 1.12.1
offered "" "Latitude 7490" 1.25.0
offered "" "Inspiron 7490 2n1" 1.25.0
offered "" "20AMS3RH00" 1.25.0

# 2. purple-setvar.efi changes the byte only when it holds the expected value.
#    Each run is one start of OVMF; the variable store carries over. Enter is
#    typed every second, which is what the result screen waits for.
"$REPO/build-scripts/efi/build.sh" "$WORK/purple-setvar.efi"
eval "$(sed -n 's/^set \(purple_ahci_switch_\(undo_\)\?args=\)/\1/p' "$REPO/config/grub/purple-variants.cfg")"
GUID=4570b7f1-ade8-4943-8dc3-406472842384
install -m 644 "$FW/edk2-i386-vars.fd" "$WORK/vars.fd"
mkdir -p "$WORK/esp/boot/grub"
cp "$WORK/purple-setvar.efi" "$WORK/iso/boot/grub/"*.cfg "$WORK/esp/boot/grub/"
ovmf() {
    local expect="$1" label="$2"; shift 2
    check "$label" "$( (while sleep 1; do printf '\r'; done) | timeout 90 qemu-system-x86_64 -m 256 -machine q35 \
        -drive "if=pflash,format=raw,readonly=on,file=$FW/edk2-x86_64-code.fd" \
        -drive "if=pflash,format=raw,file=$WORK/vars.fd" \
        -drive "format=raw,file=fat:rw:$WORK/esp" -nic none -no-reboot -display none -serial stdio "$@" 2>/dev/null \
        | tr -d '\r' | sed 's/\x1b\[[0-9;]*[A-Za-z]//g' \
        | grep -o -E 'Done![^.]*is back|original setting|Done!|already set up|not what Purple expected|So sorry! Purple could not change|Secure Boot is on|NOT-OFFERED|STORED' | head -1 || true)" "$expect"
}
# A 0x48-byte store with $1 at offset 0x44.
store() { printf 'setvar PchSetup -guid %s -bs -rt -nv =H%0136d%s000000\n' "$GUID" 0 "$1"; }
shell() { printf '%s\n' "$3" > "$WORK/esp/startup.nsh"; ovmf "$1" "$2"; }
run="fs0:\\boot\\grub\\purple-setvar.efi"
shell "Done!"                    "RAID (01) is changed"              "$(store 01)"$'\n'"$run $purple_ahci_switch_args"
shell "already set up"           "the change survived a restart"     "$run $purple_ahci_switch_args"
shell "Done! This computer's setting is back" "undo puts RAID (01) back"          "$run $purple_ahci_switch_undo_args"
shell "original setting"         "undo, second time"                 "$run $purple_ahci_switch_undo_args"
shell "not what Purple expected" "an unexpected value is left alone" "$(store 02)"$'\n'"$run $purple_ahci_switch_args"
shell "not what Purple expected" "and is still there afterwards"     "$run $purple_ahci_switch_args"
shell "So sorry! Purple could not change" "a store this computer lacks"       "$run NoSuchStore 0x44 1 0"
shell "So sorry! Purple could not change" "an offset past the end"            "$run PchSetup 0x48 1 0"
shell "So sorry! Purple could not change" "missing arguments"                 "$run PchSetup 0x44"

# 3. The menu entry itself, run by an EFI GRUB (GRUB_EFI_DIR, or the one next to grub-mkstandalone).
GRUB_EFI_DIR="${GRUB_EFI_DIR:-$(dirname "$(readlink -f "$(command -v grub-mkstandalone)")")/../lib/grub/x86_64-efi}"
if [ ! -d "$GRUB_EFI_DIR" ]; then
    echo "skip  menu entry under an EFI GRUB: no x86_64-efi modules (set GRUB_EFI_DIR)"
    exit "$FAILED"
fi
shell "STORED" "(RAID again for the menu entry)" "$(store 01)"$'\n'"echo STORED"$'\n'"reset"
rm "$WORK/esp/startup.nsh"
mkdir -p "$WORK/esp/EFI/BOOT"
entry() {
    local expect="$1" label="$2" before="$3"; shift 3
    cat > "$WORK/entry.cfg" <<CFG
serial; terminal_output serial console
insmod part_msdos; insmod fat
search --file --set=root /boot/grub/purple-ahci-switch.cfg
$before
source /boot/grub/purple-ahci-switch.cfg
set default=0
set timeout=1
menuentry "This laptop is not offered the switch" { echo NOT-OFFERED; sleep 1; halt }
CFG
    grub-mkstandalone -d "$GRUB_EFI_DIR" -O x86_64-efi -o "$WORK/esp/EFI/BOOT/BOOTX64.EFI" "boot/grub/grub.cfg=$WORK/entry.cfg"
    ovmf "$expect" "$label" "$@"
}
DELL=(-smbios "type=1,product=Inspiron 7490" -smbios type=0,version=1.25.0)
entry "NOT-OFFERED"       "menu on another laptop"                 ""               -smbios "type=1,product=Latitude 5480"
entry "Secure Boot is on" "menu entry with Secure Boot on"         "set lockdown=y" "${DELL[@]}"
entry "Done!"             "menu entry passes the table's arguments" ""              "${DELL[@]}"
entry "already set up"    "menu entry, second time"                ""               "${DELL[@]}"
entry "Done! This computer's setting is back" "undo entry puts it back"               "set purple_ahci_switch_undo=1" "${DELL[@]}"
entry "NOT-OFFERED"       "undo entry on another laptop"           "set purple_ahci_switch_undo=1" -smbios "type=1,product=Latitude 5480"
rm "$WORK/esp/boot/grub/purple-setvar.efi"
entry "Secure Boot is on" "menu entry when the program will not load" ""            "${DELL[@]}"
exit "$FAILED"
