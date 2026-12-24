#!/bin/bash
# Run on a dedicated Ubuntu 24.04 system from a clean, pinned RSI checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
test "$(id -u)" = 0
revision=$(git rev-parse HEAD)
test "$revision" = "${1:?expected RSI commit}"
git diff --quiet HEAD --
mff=430becdf218a4eb6b64eabf92c86831c8cfee9f9
id scorpion-shadow >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin scorpion-shadow
install -d -m 0755 /opt/scorpion
install -d -m 0750 -o root -g scorpion-shadow /etc/scorpion-shadow
release=/opt/scorpion/$revision
stage=$(mktemp -d /opt/scorpion/build.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
git archive "$revision" intelligence.py shadow_worker.py paper_shadow.py scorpion_paper.py deploy/scorpion-shadow.service | tar -x -C "$stage"
git init -q "$stage/source"
git -C "$stage/source" fetch -q --depth=1 https://github.com/ThugLyfe02/scorpion-mff-stack.git "$mff"
test "$(git -C "$stage/source" rev-parse FETCH_HEAD)" = "$mff"
mkdir "$stage/mff"
git -C "$stage/source" archive "$mff" scorpion_mff | tar -x -C "$stage/mff"
rm -rf "$stage/source"
chmod 755 "$stage"
systemd-analyze verify "$stage/deploy/scorpion-shadow.service"
if ! test -d "$release"; then
    mv "$stage" "$release"
fi
ln -sfn "$release" /opt/scorpion/.next
mv -Tf /opt/scorpion/.next /opt/scorpion/current
install -m 0644 "$release/deploy/scorpion-shadow.service" /etc/systemd/system/
systemctl daemon-reload
if [[ ${2:-} == --start ]]; then
    for file in config.json book.json APCA_API_KEY_ID APCA_API_SECRET_KEY SCORPION_DISCORD_BOT_TOKEN; do
        test -s "/etc/scorpion-shadow/$file"
    done
    systemctl enable scorpion-shadow
    systemctl restart scorpion-shadow
fi
