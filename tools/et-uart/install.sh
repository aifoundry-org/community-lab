#!/bin/sh
# install.sh: install, check or remove et-uart on this host. Run as root from this directory.
#   sudo ./install.sh              install or update, enable, (re)start, show status (idempotent)
#   sudo ./install.sh --check      compare installed files with these, show status
#   sudo ./install.sh --uninstall  stop, disable, remove files and the et-uart user
set -eu
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "install.sh: run as root" >&2; exit 2; }
FILES="et-uart|/usr/local/bin/et-uart|0755 et-uart.service|/etc/systemd/system/et-uart.service|0644 60-et-uart.sudoers|/etc/sudoers.d/60-et-uart|0440"
case "${1:-}" in
--check)
    for f in $FILES; do src=${f%%|*}; rest=${f#*|}; dst=${rest%%|*}
        if cmp -s "$src" "$dst"; then echo "same     $dst"; else echo "DIFFERS  $dst"; fi; done
    systemctl --no-pager status et-uart | head -5; /usr/local/bin/et-uart status; exit 0 ;;
--uninstall)
    systemctl disable --now et-uart 2>/dev/null || true
    for f in $FILES; do rest=${f#*|}; rm -f "${rest%%|*}"; done
    rm -rf /usr/local/lib/et-uart /etc/modules-load.d/et-uart.conf /etc/udev/rules.d/60-et-uart-usbmon.rules
    systemctl daemon-reload; userdel et-uart 2>/dev/null || true; echo "install.sh: removed"; exit 0 ;;
"") ;;
*) echo "usage: install.sh [--check|--uninstall]" >&2; exit 2 ;;
esac
if [ ! -x /usr/bin/tmux ]; then
    # Only a snap tmux (or none): unpack Ubuntu's tmux for et-uart alone, without installing the package, so the
    # users' own `tmux` stays what it was. Its libraries are the ones any Ubuntu 24.04 desktop has.
    t=$(mktemp -d); (cd "$t" && apt-get download tmux >/dev/null && dpkg -x tmux_*.deb x)
    ! ldd "$t/x/usr/bin/tmux" | grep -q "not found" || { echo "install.sh: tmux libraries missing" >&2; exit 1; }
    install -d -m 0755 /usr/local/lib/et-uart
    install -m 0755 "$t/x/usr/bin/tmux" /usr/local/lib/et-uart/tmux.new && mv -f /usr/local/lib/et-uart/tmux.new /usr/local/lib/et-uart/tmux
    rm -rf "$t"; echo "install.sh: using $(/usr/local/lib/et-uart/tmux -V) from /usr/local/lib/et-uart/tmux"
fi
visudo -cqf 60-et-uart.sudoers
getent passwd et-uart >/dev/null || useradd --system --user-group --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin --comment "et-uart serial console reader" et-uart
if grep -q '^[^#]*[[:space:]]sniff' /etc/et-uart.conf 2>/dev/null; then
    # A console in /etc/et-uart.conf is sniffed over usbmon: load usbmon at boot and let et-uart read it.
    echo usbmon > /etc/modules-load.d/et-uart.conf
    echo 'SUBSYSTEM=="usbmon", GROUP="et-uart", MODE="0640"' > /etc/udev/rules.d/60-et-uart-usbmon.rules
    modprobe usbmon; udevadm control --reload; udevadm trigger --subsystem-match=usbmon --action=add; udevadm settle
fi
for f in $FILES; do src=${f%%|*}; rest=${f#*|}; dst=${rest%%|*}; mode=${rest#*|}
    install -o root -g root -m "$mode" "$src" "$dst.new" && mv -f "$dst.new" "$dst"; done
systemctl daemon-reload
systemctl enable et-uart >/dev/null 2>&1
systemctl restart et-uart
sleep 1
/usr/local/bin/et-uart status
