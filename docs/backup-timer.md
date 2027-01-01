# Scheduled backup and restore verification

## Cron

Cron, daily at 03:15, for app `gallery`:

```cron
15 3 * * * cd /srv/tinystack && .venv/bin/tinystack-fleet backup fleet-out gallery && .venv/bin/tinystack-fleet verify "$(ls -t fleet-out/backups/gallery/*.tar.gz | head -n 1)" >> /var/log/tinystack-verify.log 2>&1
```

## systemd timer

Example systemd service `/etc/systemd/system/tinystack-verify.service`.
Systemd instance names cannot contain slashes, so the example uses fixed paths instead of `<fleet>:<app>`.
Adjust the paths to your fleet.

```ini
[Unit]
Description=TinyStack Fleet backup and restore verification

[Service]
Type=oneshot
WorkingDirectory=/srv/tinystack
ExecStart=/srv/tinystack/.venv/bin/tinystack-fleet backup /srv/tinystack/fleet-out gallery
ExecStart=/bin/sh -c '/srv/tinystack/.venv/bin/tinystack-fleet verify "$(ls -t /srv/tinystack/fleet-out/backups/gallery/*.tar.gz | head -n 1)"'
```

Timer `/etc/systemd/system/tinystack-verify.timer`:

```ini
[Unit]
Description=Daily TinyStack Fleet restore verification

[Timer]
OnCalendar=*-*-* 03:15:00
Persistent=true

[Install]
WantedBy=timers.target
```

Enable it with `systemctl enable --now tinystack-verify.timer`.
`verify` exits with 2 when a backup is broken, so a failed unit is visible in
`systemctl --failed`.
