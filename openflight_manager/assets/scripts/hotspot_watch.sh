#!/bin/sh
# Installed by OpenFlight Manager (Settings > System > Hotspot) and run
# as root by openflight-hotspot.service, with or without the Manager.
#
# Starts the hotspot once Wi-Fi has been missing for a while. The
# hotspot profile never autoconnects, so every boot tries the saved
# networks first and a hotspot that fails leaves NetworkManager free to
# join them. A hotspot started from here is stopped now and then, while
# nobody uses it, to look for the saved networks again: the radio can't
# do both at once.

LC_ALL=C
export LC_ALL

CONF=${OF_HOTSPOT_CONF:-/etc/openflight-hotspot.conf}
RUN=${OF_HOTSPOT_RUN:-/run/openflight-hotspot}
LEASES=${OF_HOTSPOT_LEASES:-/var/lib/NetworkManager}
UPTIME=${OF_HOTSPOT_UPTIME:-/proc/uptime}
UUID=0f1b7c1e-6f70-4e66-8a4c-6f70656e666c

AUTO=0
# Seconds without Wi-Fi before the hotspot starts. A join in progress
# gets longer, but not forever: wrong passwords retry endlessly.
WAIT=30
WAIT_JOINING=90
# Seconds an unused hotspot runs before saved networks are looked for.
RECHECK=600
# Seconds to leave Wi-Fi alone after the hotspot failed to start.
RETRY=300
TICK=5

# shellcheck disable=SC1090
[ -r "$CONF" ] && . "$CONF"

mkdir -p "$RUN"
# The Manager (not root) writes an uptime here to keep the hotspot off
# while someone is choosing a network.
[ -e "$RUN/hold" ] || : > "$RUN/hold"
chmod 666 "$RUN/hold"

missing_since=
unused_since=
retry_at=0

publish() {
    [ "$(cat "$RUN/state" 2>/dev/null)" = "$1" ] || echo "$1" > "$RUN/state"
}

held() {
    until=$(head -c 12 "$RUN/hold" | tr -cd 0-9)
    [ -n "$until" ] && [ "$until" -gt "$now" ] \
        && [ "$until" -le $((now + 300)) ]
}

has_saved_networks() {
    nmcli -t -f UUID,TYPE connection show \
        | grep ':802-11-wireless$' | grep -qv "^$UUID:"
}

# "mac<TAB>ip<TAB>name" for every connected device.
write_devices() {
    leases="$LEASES/dnsmasq-$dev.leases"
    [ -r "$leases" ] || leases=/dev/null

    awk -v OFS='\t' '
        FILENAME == "-" {
            if ($1 == "Station") print $2, ip[$2], name[$2]
            next
        }
        { ip[$2] = $3; name[$2] = ($4 == "*" ? "" : $4) }
    ' "$leases" - > "$RUN/devices.new" <<STATIONS
$stations
STATIONS
    mv "$RUN/devices.new" "$RUN/devices"
}

hotspot_on() {
    missing_since=
    publish on
    rm -f "$RUN/error"

    # Without a station list, assume it is in use.
    stations=$(iw dev "$dev" station dump) || { unused_since=; return; }
    write_devices

    if [ -n "$stations" ] || [ ! -e "$RUN/auto" ]; then
        unused_since=
        return
    fi

    [ -n "$unused_since" ] || unused_since=$now

    if [ $((now - unused_since)) -ge "$RECHECK" ]; then
        unused_since=$now

        if has_saved_networks; then
            echo "Nobody is using the hotspot; looking for saved Wi-Fi."
            nmcli connection down uuid "$UUID"
        fi
    fi
}

hotspot_off() {
    unused_since=
    publish off
    rm -f "$RUN/auto" "$RUN/devices"
}

start_hotspot() {
    echo "No Wi-Fi for $((now - missing_since)) s; starting the hotspot."
    missing_since=

    if output=$(nmcli -w 45 connection up uuid "$UUID" ifname "$dev" 2>&1)
    then
        : > "$RUN/auto"
        return
    fi

    echo "The hotspot did not start: $output"
    echo "$output" | tail -n 1 > "$RUN/error"
    nmcli connection down uuid "$UUID" 2>/dev/null
    # Back to normal Wi-Fi.
    nmcli device set "$dev" autoconnect yes
    retry_at=$((now + RETRY))
}

tick() {
    read -r up _ < "$UPTIME"
    now=${up%%.*}

    IFS=: read -r dev _ state active <<DEVICE
$(nmcli -t -f DEVICE,TYPE,STATE,CON-UUID device | grep '^[^:]*:wifi:' | head -n 1)
DEVICE

    if [ "$active" = "$UUID" ]; then
        # Still starting or stopping: neither on nor off yet.
        [ "$state" = connected ] && hotspot_on
        return
    fi

    hotspot_off

    case $state in
        disconnected) limit=$WAIT ;;
        connecting*) limit=$WAIT_JOINING ;;
        # Connected, switched off, or no adapter: nothing to do.
        *) missing_since=; return ;;
    esac

    [ -n "$missing_since" ] || missing_since=$now

    if [ "$AUTO" = 1 ] && [ $((now - missing_since)) -ge "$limit" ] \
        && [ "$now" -ge "$retry_at" ] && ! held
    then
        start_hotspot
    fi
}

while :; do
    tick

    # Tests step it by hand, one line per tick.
    if [ "$TICK" = 0 ]; then
        echo tick
        read -r _ || exit 0
    else
        sleep "$TICK"
    fi
done
