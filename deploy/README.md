# DigitalOcean private observer

Use a dedicated Ubuntu 24.04 Droplet with systemd, Python 3.12, Git, CA
certificates and tzdata. No application listener is required. Restrict
administration to the operator. Do not put secrets in user data, shell
arguments, repository files, chat or Actions. The installer stages a pinned
MFF parser and the observer from the selected RSI commit. Run from a clean
root-owned checkout on a dedicated machine.

    bash deploy/install.sh "$(git rev-parse HEAD)"
    sudo -u scorpion-shadow /usr/bin/python3 -I -B deploy/qualify.py

The second command requires a checkout readable by the service user and
uses an offline test fixture. It does not activate network collection.
Provision these files under /etc/scorpion-shadow using the private secret
store. Use root-only mode 0600 for APCA_API_KEY_ID, APCA_API_SECRET_KEY
and SCORPION_DISCORD_BOT_TOKEN. Use root:scorpion-shadow 0640 for config.json
and book.json, in the format described in the main README. Pin the paper
account, authorized Options King author/channel, initial cursors and symbols.
Require actual SIP/OPRA entitlements for selected symbols. Keep the order
journal current with atomic replacements. Only after provisioning:

    bash deploy/install.sh "$(git rev-parse HEAD)" --start
    systemctl is-enabled scorpion-shadow
    systemctl is-active scorpion-shadow

Inspect /var/lib/scorpion-shadow/status.json privately. Require a fresh
heartbeat, successful provider calls, increasing source cursors when events
arrive, current quotes during market hours and independent fill reconciliation.
A running process or a successful empty page is not evidence of a new event.
The observer polls every 15 seconds when healthy. It is not tick capture.
Stale quotes outside market hours mark that source degraded. Backoff is per
source. A watchdog restarts stuck loops. The state directory contains the
SQLite ledger and seven daily local copies. Arrange encrypted off-host
backups and disk monitoring before relying on the service. Local copies
share the disk failure domain. Pause with systemctl stop scorpion-shadow.
