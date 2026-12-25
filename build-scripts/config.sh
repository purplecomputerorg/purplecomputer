#!/usr/bin/env bash
# Purple Computer Build Configuration

# What reaches Studio's deploy: Studio and the Purple it bundles (scripts/studio_bundle.py).
STUDIO_PATHS=(studio purplecomputer packs scripts/studio_bundle.py scripts/voice_model.sh)

# Paths
INSTALLER_BASE="/opt/purple-installer"
BUILD_DIR="$INSTALLER_BASE/build"
OUTPUT_DIR="$INSTALLER_BASE/output"
TEST_DIR="$INSTALLER_BASE/test-results"

# Ubuntu Server ISO (initramfs injection architecture). The golden image's
# distro and arch live in 00-build-golden-image.sh (PURPLE_ARCH).
# old-releases: Ubuntu moves a point release there once a newer one is out.
UBUNTU_ISO_URL="https://old-releases.ubuntu.com/releases/24.04.1/ubuntu-24.04.1-live-server-amd64.iso"
UBUNTU_ISO_NAME="ubuntu-24.04.1-live-server-amd64.iso"
UBUNTU_ISO_SHA256="e240e4b801f7bb68c20d1356b60968ad0c33a41d00d828e74ceb3364a0317be9"


# Where 'just build --ref <commit>' keeps an old commit's build state (its own
# golden image and output dir), so it never clobbers the current build. Flash
# from it with 'just flash --ref <commit>' (which also finds an ordinary build
# of that commit still in the output dir).
archive_dir_for_ref() {
    local hash
    hash="$(git -C "$(dirname "${BASH_SOURCE[0]}")/.." rev-parse --short "$1")" || return 1
    echo "$INSTALLER_BASE/archive/$hash"
}

# variant_path <stem> <standard|backup|debug>
variant_path() {
    case "$2" in
        backup) echo "$1.with-backup.iso" ;;
        debug)  echo "$1.debug.iso" ;;
        *)      echo "$1.iso" ;;
    esac
}

variant_label() {
    case "$1" in
        backup) echo "standard + backup image, for shipped USBs" ;;
        debug)  echo "debug boot menu" ;;
        *)      echo "standard" ;;
    esac
}

# The ISO variants a build produces, given current PURPLE_WITH_BACKUP_ISO.
planned_iso_variants() {
    echo standard
    [ "${PURPLE_WITH_BACKUP_ISO:-0}" = "1" ] && echo backup
    echo debug
    return 0
}

# The 32-bit payload is rebuilt by a full build, and by a fast one given --32 (otherwise fast reuses the last one).
builds_i386() {
    [ "${START_STEP:-0}" -le 0 ] && { [ "${FAST_BUILD:-0}" != "1" ] || [ "${PURPLE_FAST_I386:-0}" = "1" ]; }
}

# A full build (step 0, not --fast) ends with the Raspberry Pi card image.
pi_in_full_build() {
    [ "${FAST_BUILD:-0}" != "1" ] && [ "${START_STEP:-0}" -le 0 ]
}

# pi_image_for_commit <short hash>: newest full (not --fast) Pi image of that commit, or nothing.
pi_image_for_commit() {
    # ls fails on no match, which under the callers' pipefail would kill them silently
    { ls -t "$OUTPUT_DIR"/purple-pi-*-"$1".img.xz 2>/dev/null || true; } | head -1
}

# planned_build_stem <commit> [name]: path stem (no variant suffix) a build of
# that commit writes today, given FAST_BUILD; name defaults to purple-installer.
# The commit keeps a same-day build of another branch from overwriting this one.
planned_build_stem() {
    local tag=""
    [ "${FAST_BUILD:-0}" = "1" ] && tag="-fast"
    echo "$OUTPUT_DIR/${2:-purple-installer}-$(date +%Y%m%d)-${1}${tag}"
}

# Human-readable list of the ISO files a build will produce.
planned_iso_names() {
    local stem variant
    stem="$(planned_build_stem "$PURPLE_COMMIT")"
    for variant in $(planned_iso_variants); do
        echo "$(basename "$(variant_path "$stem" "$variant")")  ($(variant_label "$variant"))"
    done
    if pi_in_full_build; then echo "$(basename "$(planned_build_stem "$PURPLE_COMMIT" purple-pi)").img.xz  (Raspberry Pi card image)"; fi
}

# The source commit baked into an ISO: the .commit sidecar, or for older
# builds the hash inside a build-* version stamp.
iso_commit() {
    local c v
    c="$(tr -d '[:space:]' 2>/dev/null < "$1.commit" || true)"
    v="$(tr -d '[:space:]' 2>/dev/null < "$1.version" || true)"
    if [[ -z "$c" || "$c" == unknown ]]; then
        [[ "$v" =~ ^build-([0-9a-f]+)- ]] && c="${BASH_REMATCH[1]}" || c=""
    fi
    echo "$c"
}

# Stem of an existing build of git commit <hash> that already has every variant
# the current settings would produce, or nothing. Lets a build skip itself.
existing_build_for_hash() {
    local hash="$1" is_fast vf stem variant found=""
    # Date-stamped names, so the last glob match is the newest build.
    for vf in "$OUTPUT_DIR"/purple-installer-*.iso.version; do
        [ -f "$vf" ] || continue
        [ "$(iso_commit "${vf%.version}")" = "$hash" ] || continue
        stem="${vf%.iso.version}"
        stem="${stem%.with-backup}"
        stem="${stem%.debug}"
        [[ "$stem" == *-fast ]] && is_fast=1 || is_fast=0
        [ "$is_fast" = "${FAST_BUILD:-0}" ] || continue
        for variant in $(planned_iso_variants); do
            [ -f "$(variant_path "$stem" "$variant")" ] || continue 2
        done
        ! pi_in_full_build || [ -n "$(pi_image_for_commit "$hash")" ] || continue
        found="$stem"
    done
    [ -n "$found" ] || return 1
    echo "$found"
}
