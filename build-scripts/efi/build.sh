#!/usr/bin/env bash
# Builds purple-setvar.efi with gnu-efi. Usage: build.sh OUT.efi
# GNUEFI is the gnu-efi install prefix (/usr on Ubuntu).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="$1"
GNUEFI="${GNUEFI:-/usr}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

gcc -I"$GNUEFI/include/efi" -I"$GNUEFI/include/efi/x86_64" -DGNU_EFI_USE_MS_ABI \
    -Os -Wall -Werror -ffreestanding -fpic -fshort-wchar -fno-stack-protector -fno-strict-aliasing \
    -mno-red-zone -c "$HERE/purple-setvar.c" -o "$TMP/setvar.o"
ld -nostdlib -shared -Bsymbolic -znocombreloc -L"$GNUEFI/lib" -T "$GNUEFI/lib/elf_x86_64_efi.lds" \
    "$GNUEFI/lib/crt0-efi-x86_64.o" "$TMP/setvar.o" -o "$TMP/setvar.so" -lgnuefi -lefi
objcopy -j .text -j .sdata -j .data -j .rodata -j .dynamic -j .dynsym -j .rel -j .rela \
    -j '.rel.*' -j '.rela.*' -j .reloc --target efi-app-x86_64 --subsystem=10 "$TMP/setvar.so" "$OUT"
