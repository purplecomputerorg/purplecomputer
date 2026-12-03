#!/usr/bin/env bash
# Build PurpleOS installer in Docker (Initramfs injection architecture)
# Usage: ./build-in-docker.sh [step]
#   step: optional step number to start from (0-1, default: 0)
#     0 = build golden image (pre-built Ubuntu system)
#     1 = remaster Ubuntu Server ISO (inject hook into initramfs)
#   --fast: light compression, no Pi image, and the last 32-bit payload reused; add --32 to rebuild that too
#   --pi: build the Raspberry Pi card image (purple-pi-<date>-<commit>.img.xz) instead of the ISOs

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/config.sh"
source "$SCRIPT_DIR/image-lib.sh"
IMAGE_NAME="purple-installer-builder"
FAST_BUILD=0
PI_BUILD=0

# Parse arguments
START_STEP=0
BUILD_REF=""
FORCE_BUILD=0
while [ $# -gt 0 ]; do
    case "$1" in
        --fast) FAST_BUILD=1 ;;
        --32) export PURPLE_FAST_I386=1 ;;
        --pi) PI_BUILD=1 ;;
        --force) FORCE_BUILD=1 ;;
        --ref) BUILD_REF="$2"; shift ;;
        --stop) STOP=1 ;;
        --status) STATUS=1 ;;
        *) START_STEP="$1" ;;
    esac
    shift
done

GREEN='\033[0;32m'
BLUE='\033[0;34m'
NC='\033[0m'

log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_step() { echo -e "${BLUE}[STEP]${NC} $1"; }

# Build an old commit without touching current state: check it out into a
# temp worktree and point every mount at archive/<hash>, which holds its own
# golden image and output dir. Flash the result with 'just flash --ref <hash>'.
setup_ref_build() {
    HOST_INSTALLER_DIR="$(archive_dir_for_ref "$BUILD_REF")" || exit 1
    local hash="${HOST_INSTALLER_DIR##*/}" main_repo="$PROJECT_DIR"
    WORKTREE_DIR="$HOST_INSTALLER_DIR/src"
    # /opt/purple-installer is root-owned (normally only docker writes there),
    # so the host-side prep needs sudo and a user-owned archive dir.
    sudo install -d -o "$(id -u)" -g "$(id -g)" \
        "$HOST_INSTALLER_DIR" "$HOST_INSTALLER_DIR/build"
    if [ -e "$WORKTREE_DIR" ]; then
        git -C "$main_repo" worktree remove --force "$WORKTREE_DIR" 2>/dev/null || rm -rf "$WORKTREE_DIR"
        git -C "$main_repo" worktree prune
    fi
    git -C "$main_repo" worktree add --detach "$WORKTREE_DIR" "$hash"
    trap "git -C '$main_repo' worktree remove --force '$WORKTREE_DIR' 2>/dev/null || true" EXIT
    # Reuse the already-downloaded Ubuntu ISO instead of fetching it again
    if [ -f "$BUILD_DIR/$UBUNTU_ISO_NAME" ] && [ ! -e "$HOST_INSTALLER_DIR/build/$UBUNTU_ISO_NAME" ]; then
        sudo ln "$BUILD_DIR/$UBUNTU_ISO_NAME" "$HOST_INSTALLER_DIR/build/$UBUNTU_ISO_NAME" 2>/dev/null || \
            sudo cp "$BUILD_DIR/$UBUNTU_ISO_NAME" "$HOST_INSTALLER_DIR/build/$UBUNTU_ISO_NAME"
    fi
    PROJECT_DIR="$WORKTREE_DIR"
    BUILD_CTX="$WORKTREE_DIR/build-scripts"
    IMAGE_NAME="$IMAGE_NAME-$hash"
    OUTPUT_DIR="$HOST_INSTALLER_DIR/output"
    log_info "Building commit $hash in isolation under $HOST_INSTALLER_DIR"
}

# The build takes hours, so stop early when this exact commit is already sitting
# in the output dir. Only trustworthy on a clean tree: uncommitted edits ship in
# the image but leave the hash alone.
skip_if_already_built() {
    local hash existing variant path
    [ "$FORCE_BUILD" = "1" ] && return 0
    hash="$(git -C "$PROJECT_DIR" rev-parse --short HEAD 2>/dev/null)" || return 0
    existing="$(existing_build_for_hash "$hash")" || return 0
    if [ -n "$(git -C "$PROJECT_DIR" status --porcelain 2>/dev/null)" ]; then
        log_info "Commit $hash is already built, but the tree has uncommitted changes, so building anyway."
        return 0
    fi
    log_info "Commit $hash is already built and the tree is clean, so there is nothing to do."
    log_info "In $(dirname "$existing"):"
    for variant in $(planned_iso_variants); do
        path="$(variant_path "$existing" "$variant")"
        log_info "  $(basename "$path")  ($(variant_label "$variant"), $(du -h "$path" | cut -f1))"
    done
    log_info "Flash it with 'just flash', or rebuild anyway with --force."
    exit 0
}

# Say up front exactly what is about to be built, and settle the version the
# image gets stamped with. Resolved on the host where git works (the container
# hits safe.directory errors).
resolve_and_log_source() {
    local git_hash dirty=""
    git_hash=$(git -C "$PROJECT_DIR" rev-parse --short HEAD 2>/dev/null || echo "unknown")
    PURPLE_COMMIT="${PURPLE_COMMIT:-$git_hash}"
    PURPLE_VERSION="${PURPLE_VERSION:-$(image_version "$PROJECT_DIR")}"
    PURPLE_VERSION="${PURPLE_VERSION:-build-${git_hash}-$(date +%Y%m%d)}"
    if [ -n "$BUILD_REF" ]; then
        log_info "Ref: $BUILD_REF (built in isolation)"
    else
        [ -z "$(git -C "$PROJECT_DIR" status --porcelain 2>/dev/null)" ] || dirty=" + uncommitted changes"
        log_info "Branch: $(git -C "$PROJECT_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "?")$dirty"
    fi
    log_info "Commit: $(git -C "$PROJECT_DIR" log -1 --format='%h %s' 2>/dev/null || echo "$git_hash")"
    log_info "Version: $PURPLE_VERSION"
}

BUILD_LABEL="purple-build"

running_builds() {
    docker ps -q --filter "label=$BUILD_LABEL${1:+=$1}"
}

# SIGTERM reaches every build process (tini, see docker run below), so each
# script's EXIT trap unmounts and frees its loop devices before the timeout.
stop_builds() {
    local ids
    ids="$(running_builds)"
    if [ -n "$ids" ]; then
        log_info "Stopping the running build (cleanup can take a minute)..."
        docker stop -t 120 $ids >/dev/null
    else
        log_info "No build is running."
    fi
    release_build_resources
    log_info "Stopped. ISOs, golden images, the Ubuntu ISO and the Docker image are kept; the next build starts clean."
}

# Frees whatever a killed build still holds (mounts, kpartx maps, loop devices,
# half-written .part files). Only call with no build running.
release_build_resources() {
    local m loop
    for _ in 1 2 3; do
        for m in $(mount | awk -v b="$INSTALLER_BASE" 'index($3, b) == 1 { print $3 }' | sort -r); do
            log_info "  Unmounting $m"
            sudo umount -l "$m" 2>/dev/null || true
        done
    done
    for loop in $(sudo losetup -a | grep -E "$INSTALLER_BASE|purple-os\.img|\(deleted\)" | cut -d: -f1); do
        log_info "  Releasing $loop"
        sudo kpartx -d "$loop" 2>/dev/null || true
        sudo losetup -d "$loop" 2>/dev/null || true
    done
    sudo find "$INSTALLER_BASE" -name '*.part' -print -delete | sed 's/^/  Removed partial /'
    if mount | grep -q "$INSTALLER_BASE" || sudo losetup -a | grep -qE "$INSTALLER_BASE|purple-os\.img"; then
        echo "Some build resources are still held; a reboot frees them." >&2
        return 1
    fi
}

# What each running build is doing and when its stages should finish (build-eta.sh).
show_status() {
    local id dir
    for id in $(running_builds); do
        dir="$(docker inspect -f "{{ index .Config.Labels \"$BUILD_LABEL\" }}" "$id")"
        echo "Build in $dir:"
        cat "$dir/build/build-status" 2>/dev/null || echo "  (no stage reached yet)"
    done
    [ -n "$(running_builds)" ] || { log_info "No build is running. Last one:"; cat "$BUILD_DIR/build-status" 2>/dev/null; }
    return 0
}

refuse_if_already_running() {
    [ -z "$(running_builds "$HOST_INSTALLER_DIR")" ] && return 0
    echo "A build is already running in $HOST_INSTALLER_DIR. Stop it first: just build-stop" >&2
    exit 1
}

main() {
    cd "$SCRIPT_DIR"
    if [ "${STOP:-0}" = "1" ]; then
        stop_builds
        return
    fi
    if [ "${STATUS:-0}" = "1" ]; then
        show_status
        return
    fi

    PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
    HOST_INSTALLER_DIR="$INSTALLER_BASE"
    BUILD_CTX="$SCRIPT_DIR"
    if [ -n "$BUILD_REF" ]; then
        setup_ref_build
    fi
    refuse_if_already_running
    resolve_and_log_source
    if [ "$PI_BUILD" = "1" ]; then
        log_info "Build plan: Raspberry Pi card image (arm64, emulated, the slow step)"
        log_info "Will produce in $OUTPUT_DIR:"
        log_info "  $(basename "$(planned_build_stem "$PURPLE_COMMIT" purple-pi)").img.xz"
    else
        skip_if_already_built
        if [ "$START_STEP" -ge 1 ]; then
            log_info "Build plan: ISOs only (reusing existing golden image)"
        else
            log_info "Build plan: golden image (the slow step), then ISOs"
        fi
        log_info "Will produce in $OUTPUT_DIR:"
        planned_iso_names | while read -r line; do log_info "  $line"; done
    fi

    # Build Docker image
    log_step "Building Docker image..."
    docker build -t "$IMAGE_NAME" "$BUILD_CTX"

    # Run build in container
    log_info "Running build in container (starting from step $START_STEP)..."
    log_info "Architecture: Initramfs Injection"
    log_info "  - We download official Ubuntu Server ISO"
    log_info "  - We inject a hook script into the initramfs"
    log_info "  - Squashfs and boot stack remain untouched"

    # Bash as PID 1 ignores Ctrl+C; tini forwards it to the whole build so it stops cleanly.
    docker run --rm --privileged --init \
        -e TINI_KILL_PROCESS_GROUP=1 \
        --label "$BUILD_LABEL=$HOST_INSTALLER_DIR" \
        -v "$BUILD_CTX:/build" \
        -v "$PROJECT_DIR:/purple-src" \
        -v "$HOST_INSTALLER_DIR:$INSTALLER_BASE" \
        -v /etc/localtime:/etc/localtime:ro \
        -e "PURPLE_VERSION=${PURPLE_VERSION}" \
        -e "PURPLE_COMMIT=${PURPLE_COMMIT}" \
        -e "FAST_BUILD=${FAST_BUILD}" \
        -e "PURPLE_FAST_I386=${PURPLE_FAST_I386:-0}" \
        -e "PURPLE_PI=${PI_BUILD}" \
        -e "PURPLE_WITH_BACKUP_ISO=${PURPLE_WITH_BACKUP_ISO:-}" \
        "$IMAGE_NAME" \
        /build/build-all.sh "$START_STEP"

    if [ "$PI_BUILD" = "1" ]; then
        "$SCRIPT_DIR/link-iso.sh" "$(ls -t "$OUTPUT_DIR"/purple-pi-*.img.xz | head -1)"
    fi

    log_info "Build complete!"
    log_info "Output in: $OUTPUT_DIR/"
}

main "$@"
