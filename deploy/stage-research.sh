#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
test "$(id -u)" = 0
revision=$(git rev-parse HEAD)
test "$revision" = "${1:?expected exact revision}"
git diff --quiet HEAD --
/usr/bin/python3 -I -c 'import cryptography'
case "${2:-}" in
    custody)
        role=rsi-custody
        test ! -e /opt/scorpion/current
        test ! -e /opt/rsi-canary/current
        id "$role" >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$role"
        group=$role
        ;;
    canary)
        role=rsi-canary
        group=scorpion-shadow
        id "$group" >/dev/null
        test ! -e /opt/rsi-custody/current
        ;;
    *) exit 2 ;;
esac
root=/opt/$role
install -d -m 0755 "$root"
install -d -m 0750 -g "$group" "/etc/$role"
stage=$(mktemp -d "$root/stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
git archive "$revision" campaign.py research.py depth.py arena.py trust.py paper_shadow.py | tar -x -C "$stage"
chmod 0755 "$stage"
if ! test -d "$root/$revision"; then
    mv "$stage" "$root/$revision"
fi
ln -sfn "$root/$revision" "$root/.next"
mv -Tf "$root/.next" "$root/current"
install -m 0644 "deploy/$role.service" /etc/systemd/system/
if test "$role" = rsi-canary; then
    install -m 0644 deploy/rsi-canary.timer /etc/systemd/system/
fi
systemctl daemon-reload
systemd-analyze verify "/etc/systemd/system/$role.service"
