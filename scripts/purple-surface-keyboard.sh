#!/bin/sh
# Purple Computer: Surface Laptops reach their keyboard through a controller
# whose driver sometimes fails to start at boot, and the kernel never tries
# again. Binding it by hand does. guides/surface-support.md
SYS="${PURPLE_SYSFS:-/sys}"
DRIVER="$SYS/bus/serial/drivers/surface_serial_hub"
[ -d "$DRIVER" ] || exit 0

for dev in "$SYS"/bus/serial/devices/*-*; do
    [ -e "$dev" ] && [ ! -e "$dev/driver" ] || continue
    name=${dev##*/}
    for try in 1 2 3 4 5; do
        echo "$name" > "$DRIVER/bind" 2>/dev/null
        [ -e "$dev/driver" ] && break
        sleep "${PURPLE_SURFACE_RETRY_S:-1}"
    done
    if [ -e "$dev/driver" ]; then
        echo "$name had no driver, started it on try $try"
    else
        echo "$name has no driver and would not start"
    fi
done
