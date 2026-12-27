#!/bin/sh
# ComedyLocal on an Enigma2 receiver (OpenATV and similar). Run on the receiver:
#   wget -qO- @SERVER@/enigma2.sh | sh
#   wget -qO- @SERVER@/enigma2.sh | sh -s remove
# It adds one channel list and one small plugin that fills the guide. Nothing else is changed.

ROOT="$COMEDYLOCAL_ROOT"          # empty on a receiver; used by the tests
LISTS="$ROOT/etc/enigma2"
LIST=userbouquet.comedylocal.tv

stop_screen() {
    # With its full path: some shells have an "init" of their own, which does nothing here.
    [ -x "$ROOT/sbin/init" ] || return 0
    trap '"$ROOT/sbin/init" 3' EXIT
    "$ROOT/sbin/init" 4
    waited=0
    while pidof enigma2 >/dev/null && [ $waited -lt 30 ]; do sleep 1; waited=$((waited + 1)); done
}

# The whole script is in functions: a download cut short does nothing.
main() {
    plugins=
    for folder in "$ROOT/usr/lib/enigma2/python/Plugins/Extensions" "$ROOT/usr/lib64/enigma2/python/Plugins/Extensions"; do
        [ -d "$folder" ] && plugins="$folder" && break
    done
    if [ ! -d "$LISTS" ] || [ -z "$plugins" ]; then
        echo "This is not an Enigma2 receiver. Run the command on the receiver itself, over SSH or Telnet."
        exit 1
    fi
    if wget -qO- http://127.0.0.1/api/statusinfo 2>/dev/null | grep -qi '"isRecording": *"\{0,1\}true'; then
        echo "The receiver is recording. Nothing was changed; run the command again when it has finished."
        exit 1
    fi
    echo "The receiver's screen restarts now; it takes about a minute."
    stop_screen
    if [ "$1" = remove ]; then remove; else install; fi || { echo "FAILED: could not write the files."; exit 1; }
}

remove() {
    rm -rf "${plugins:?}/ComedyLocal"
    rm -f "${LISTS:?}/${LIST:?}"
    if [ -f "$LISTS/bouquets.tv" ] && grep -q "\"$LIST\"" "$LISTS/bouquets.tv"; then
        grep -v "\"$LIST\"" "$LISTS/bouquets.tv" > "$LISTS/bouquets.tv.new"
        mv "$LISTS/bouquets.tv.new" "$LISTS/bouquets.tv" || return 1
    fi
    echo "ComedyLocal was removed."
}

install() {
    mkdir -p "$plugins/ComedyLocal" || return 1
    : > "$plugins/ComedyLocal/__init__.py" || return 1
    echo "@SERVER@" > "$plugins/ComedyLocal/server" || return 1
    cat > "$plugins/ComedyLocal/plugin.py" <<'END_OF_COMEDYLOCAL' || return 1
@PLUGIN@
END_OF_COMEDYLOCAL
    cat > "$LISTS/$LIST" <<'END_OF_COMEDYLOCAL' || return 1
@BOUQUET@
END_OF_COMEDYLOCAL
    if ! grep -q "\"$LIST\"" "$LISTS/bouquets.tv" 2>/dev/null; then
        [ -s "$LISTS/bouquets.tv" ] || echo "#NAME Bouquets (TV)" > "$LISTS/bouquets.tv" || return 1
        [ -z "$(tail -c 1 "$LISTS/bouquets.tv")" ] || echo >> "$LISTS/bouquets.tv"
        echo "#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET \"$LIST\" ORDER BY bouquet" >> "$LISTS/bouquets.tv" || return 1
    fi
    echo "Done. The channels are in the list ComedyLocal; the guide fills within two minutes."
}

main "$@"
