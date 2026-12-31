# macOS file backups

This runner incrementally copies ordinary, browsable files between existing directories. It neither creates snapshots nor deletes destination-only files. It requires Python 3 and modern Homebrew rsync at /usr/local/bin/rsync (adjust the executable location for your installation). Local copies preserve extended attributes, ACLs and permissions. Mounted network shares and SSH destinations preserve file data, timestamps, links and extended attributes while leaving destination ACL, owner, group and mode policies intact.

## Private setup

The checked-in examples are fictional, not live backup settings. The runner never falls back to them. Keep real paths, job schedules, disk identities, hostnames, share details and logs outside Git.

Create owner-only configuration files in your home directory:

```sh
state="$HOME/Library/Application Support/rsync-backups"
mkdir -p "$state"
chmod 700 "$state"
# Only copy examples if the destination files do not already exist.
test -e "$state/jobs.json" || install -m 600 system/rsync-backups.example.json "$state/jobs.json"
test -e "$state/config.json" || install -m 600 system/rsync-backups-identities.example.json "$state/config.json"
```

Edit jobs.json with your existing source/destination mount points, single-folder names and schedule (weekday 0 is Sunday). Edit config.json with matching volume identity rules. Obtain actual local UUIDs using diskutil info, and use the exact mounted server and share for network destinations. For SSH, enroll the native remote volume UUID and use an already authenticated SSH connection with strict host key verification. Confirm the remote rsync path. Never weaken authentication or expose legacy file sharing to the internet. The runner fails closed if identities do not match or folders are absent, symlinked or on the wrong filesystem. Both JSON files must be regular files owned by you, mode 0600; keep the state directory mode 0700.

## Notifications

Use the Git-ignored system/.custom, owner-only mode 0600, with export-style assignments. Configure your own values locally; these names and fictional defaults are illustrative:

```sh
export BACKUP_SMTP_HOST=smtp.example.test
export BACKUP_SMTP_PORT=465
export BACKUP_SMTP_NAME='Backup reports'
export BACKUP_SMTP_USERNAME=sender@example.test
export BACKUP_SMTP_SENDER=sender@example.test
export BACKUP_SMTP_RECIPIENT=recipient@example.test
export BACKUP_SMTP_PASSWORD=''
```

Set the password using bin/rsync-backups --set-smtp-password (hidden input). The parser reads only the permitted assignments without executing shell code. Public host/port/name defaults in system/.env are optional; .custom takes precedence. Test with bin/rsync-backups --test-email. Never commit credentials or personal SMTP addresses, including private-file backups. SMTP uses TLS with certificate validation.

## Run and validate

- Run bin/rsync-backups --list to list configured jobs.
- Run bin/rsync-backups JOB_ID for a dry run, or all to check all jobs sequentially.
- After validating the plan, run bin/rsync-backups JOB_ID --apply --email for a real copy; existing files may be updated. Every live job requires an email report.
- The default incremental comparison is size and modification time, not a whole-file checksum audit. Verify a small copied file, a pre-existing file and a restore to separately confirm recoverability.
- Logs are local in ~/Library/Application Support/rsync-backups/logs, one per run. Live copies stream aggregate transfer progress, speed, estimated time and itemized changes. The transfer percentage is not overall completion: scanning and metadata changes can continue afterward.
- Failure reports include distinct unreadable-file counts and bounded affected paths/diagnostics. Failed transfer statistics may include failed attempts; read the full private log for details.

Generate LaunchAgent plists using bin/rsync-backups --generate-launchagents DIRECTORY. Inspect before installing under ~/Library/LaunchAgents and bootstrapping. Jobs serialize, and caffeinate prevents idle sleep during runs. Calendar jobs may execute on wake, but LaunchAgents do not independently wake or power on the Mac. Verify unattended mount readiness, backup and email behavior before switching away from an existing scheduler. Avoid competing backup schedules.

Run automated tests with /usr/bin/python3 -m unittest discover -s test -p test_rsync_backups.py. Tests use only fictional configuration and temporary directories, not live volumes or mail.
