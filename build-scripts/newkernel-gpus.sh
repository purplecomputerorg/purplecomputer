#!/usr/bin/env bash
# Prints the GRUB line naming the Intel graphics chips that only the newer
# kernel drives, as GRUB reads them (device ID, then vendor 8086).
# Usage: newkernel-gpus.sh <stock modules.alias> <newer modules.alias>
# Only i915 counts: xe needs firmware the image does not carry (lib/firmware/xe).
set -euo pipefail
ids() { sed -n 's/^alias pci:v00008086d0000\([0-9A-F]\{4\}\)sv.* i915$/\1/p' "$1" | tr A-F a-f | sort -u; }
new=$(comm -13 <(ids "$1") <(ids "$2") | paste -sd'|')
[ -z "$new" ] || echo "set purple_newkernel_gpus='^($new)8086\$'"
