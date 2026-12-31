import importlib.machinery
import importlib.util
import json
import getpass
import multiprocessing
import queue
import os
import subprocess
import sys
import pathlib
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("backup", str(ROOT / "bin" / "rsync-backups"))
spec = importlib.util.spec_from_loader(loader.name, loader)
backup = importlib.util.module_from_spec(spec)
loader.exec_module(backup)

class BackupTests(unittest.TestCase):
    def test_smtp_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            public, private = root / ".env", root / ".custom"
            public.write_text("export BACKUP_SMTP_HOST=smtp.example.test\nexport BACKUP_SMTP_PORT=465\nexport BACKUP_SMTP_NAME='Example User'\nexport BACKUP_SMTP_PASSWORD=must-not-read\n")
            other = "# Existing custom settings\nexport ANOTHER_SETTING='$(not executed)'\n\n"
            private.write_text(other + "export BACKUP_SMTP_USERNAME=sender@example.test\nexport BACKUP_SMTP_SENDER=sender@example.test\nexport BACKUP_SMTP_RECIPIENT=recipient@example.test\nexport BACKUP_SMTP_PASSWORD=''\n")
            private.chmod(0o644)
            with self.assertRaises(RuntimeError):
                backup.smtp_settings(public, private)
            private.chmod(0o600)
            with self.assertRaises(RuntimeError):
                backup.smtp_settings(public, private)
            synthetic = "A'!# $literal"
            with patch.object(backup.getpass, "getpass", return_value=synthetic):
                backup.set_smtp_password(private)
            self.assertTrue(private.read_text().startswith(other))
            self.assertEqual(private.stat().st_mode & 0o777, 0o600)
            settings = backup.smtp_settings(public, private)
            self.assertEqual(settings["password"], synthetic)
            self.assertEqual(settings["port"], 465)
            self.assertEqual(settings["name"], "Example User")
            # A checkout can remove the optional tracked defaults without breaking mail.
            with private.open("a") as f:
                f.write("export BACKUP_SMTP_HOST=private.example.test\nexport BACKUP_SMTP_PORT=465\nexport BACKUP_SMTP_NAME='Private Name'\n")
            public.write_text("export OTHER_CONFIG=1\n")
            private_only = backup.smtp_settings(public, private)
            self.assertEqual(private_only["host"], "private.example.test")
            self.assertEqual(private_only["password"], synthetic)
            public.unlink()
            self.assertEqual(backup.smtp_settings(public, private), private_only)
            with patch.object(backup, "smtp_settings", return_value=settings), patch.object(backup.smtplib, "SMTP_SSL") as mocked:
                backup.send_email({}, "Subject", "Body")
                smtp = mocked.return_value.__enter__.return_value
                smtp.login.assert_called_once_with("sender@example.test", synthetic)
                message = smtp.send_message.call_args.args[0]
                self.assertEqual(message["To"], "recipient@example.test")
                self.assertEqual(message["Subject"], "Subject")
                self.assertNotIn(synthetic, message.as_string())

    def test_rsync_failure_email(self):
        cfg = backup.read_json(ROOT / "system" / "rsync-backups.example.json")
        job = next(j for j in cfg["jobs"] if j["id"] == "local-documents")
        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "test.log"
            log.write_text("Started\n.f.......x sample\n" + "rsync: [sender] read errors mapping /source/alpha: Resource temporarily unavailable (35)\n" * 2 + "rsync: [sender] read errors mapping /source/beta: Resource temporarily unavailable (35)\nrsync: [receiver] mkdir /destination/folder failed: Permission denied (13)\nrsync error: some files/attrs were not transferred (see previous errors) (code 23)\n")
            details = backup.rsync_failure_details(log, 23)
            subject, body = backup.report(job, cfg, backup.dt.datetime.now().astimezone(), 1, True, "failed", details, {"Number of regular files transferred": 3, "Total transferred file size": 3072}, {}, log)
            self.assertIn("Backup Failed", subject)
            self.assertIn("Could not read 2 distinct source file(s): Resource temporarily unavailable (35)", body)
            self.assertEqual(body.count("/source/alpha"), 1)
            self.assertIn("/source/beta", body)
            self.assertIn("Permission denied (13)", body)
            self.assertIn("cloud-only placeholders", body)
            self.assertIn("Reported transfer bytes (may include failed attempts): 3.07 KB", body)
            self.assertIn("Reported file transfers (may include failed attempts): 3", body)
            self.assertNotIn(".f.......x sample", body)
            log.write_text("rsync: [sender] read errors mapping /source/foo: Input/output error (5)\n" + "\n".join(f"rsync: [sender] read errors mapping /source/file-{i}: Input/output error (5)" for i in range(25)))
            details = backup.rsync_failure_details(log, 23)
            self.assertIn("26 distinct source file(s)", details)
            self.assertIn("6 more; see the full log", details)
            self.assertNotIn("cloud-only placeholders", details)

    def test_schedule(self):
        config = backup.read_json(ROOT / "system" / "rsync-backups.example.json")
        self.assertEqual(len(config["jobs"]), 3)
        with tempfile.TemporaryDirectory() as tmp:
            backup.agents(config, pathlib.Path(tmp))
            plists = list(pathlib.Path(tmp).glob("*.plist"))
            self.assertEqual(len(plists), 3)
            for p in plists:
                with p.open("rb") as f:
                    v = backup.plistlib.load(f)
                j = next(j for j in config["jobs"] if p.stem.endswith("." + j["id"]))
                self.assertEqual(v["StartCalendarInterval"], [{"Weekday": day, "Hour": j["hour"], "Minute": j["minute"]} for day in j["weekdays"]])
                self.assertIn("--email", v["ProgramArguments"])

    def test_private_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "jobs.json"
            path.write_text('{"jobs": []}')
            path.chmod(0o644)
            with self.assertRaises(RuntimeError):
                backup.read_private_json(path)
            path.chmod(0o600)
            self.assertEqual(backup.read_private_json(path), {"jobs": []})
            link = pathlib.Path(tmp) / "alias.json"
            link.symlink_to(path)
            with self.assertRaises(RuntimeError):
                backup.read_private_json(link)
            with self.assertRaises(FileNotFoundError):
                backup.read_private_json(pathlib.Path(tmp) / "missing.json")

    def test_mount_guard(self):
        self.assertEqual(backup.parse_mounts("/dev/disk5 on /Volumes/Source (hfs, local, journaled)\n"), {"/Volumes/Source": ("/dev/disk5", "hfs")})
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(backup.UnsafeVolume):
                backup.checked_volume(tmp, {"uuid": "foo"}, {})

    def test_network_identity(self):
        rule = {"filesystem": "smbfs", "hosts": ["backup-host.example.test"], "share": "NetworkBackup"}
        self.assertTrue(backup.network_matches("//user@backup-host.example.test/NetworkBackup", "smbfs", rule))
        self.assertFalse(backup.network_matches("//user@other-host.example.test/NetworkBackup", "smbfs", rule))
        self.assertFalse(backup.network_matches("//user@backup-host.example.test/Other", "smbfs", rule))

    def test_command(self):
        config = {"excludes": [".Trashes"]}
        dry = backup.command("/Volumes/Source/TV Shows", config, False)
        live = backup.command("/Volumes/Source/TV Shows", config, True)
        self.assertIn("--dry-run", dry)
        self.assertNotIn("--dry-run", live)
        self.assertIn("--info=progress2", live)
        self.assertIn("--outbuf=L", live)
        self.assertNotIn("--info=progress2", dry)
        self.assertIn("--acls", live)
        network = backup.command("/Volumes/Source/TV Shows", config, True, network=True)
        self.assertNotIn("--acls", network)
        for flag in ("--no-perms", "--no-owner", "--no-group", "--xattrs"):
            self.assertIn(flag, network)
        self.assertEqual(dry[-2:], ["/Volumes/Source/TV Shows/", "./"])
        for a in live:
            self.assertFalse(a.startswith("--delete"))
            self.assertNotEqual(a, "--inplace")

    def test_parse_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "log"
            p.write_text("Number of files transferred: 3\nTotal file size: 1,234 bytes\nTotal transferred file size: 20 bytes\n")
            self.assertEqual(backup.stats(p)["Total file size"], 1234)
            self.assertEqual(backup.stats(p)["Number of files transferred"], 3)


    @unittest.skipUnless(sys.platform == "darwin" and pathlib.Path(backup.RSYNC).is_file(),
                         "requires modern macOS rsync")
    def test_real_rsync_roundtrip(self):
        config = backup.read_json(ROOT / "system" / "rsync-backups.example.json")
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            source, destination, restored = (root / name for name in ("source", "destination", "restored"))
            for folder in (source, destination, restored):
                folder.mkdir()
            (source / "modified").write_bytes(b"updated")
            (destination / "modified").write_bytes(b"old")
            (source / "new file").write_bytes(b"new")
            (destination / "destination-only").write_bytes(b"keep")
            os.link(source / "new file", source / "hardlink")
            (source / "symlink").symlink_to("new file")
            subprocess.run(["/usr/bin/xattr", "-w", "com.example.backup-test", "metadata",
                            str(source / "new file")], check=True)
            subprocess.run(["/bin/chmod", "+a", f"{getpass.getuser()} allow read",
                            str(source / "new file")], check=True)

            def sync(src, dst, apply):
                return subprocess.run(backup.command(src, config, apply), cwd=dst,
                                      capture_output=True, text=True, check=True).stdout

            def acl(path):
                return subprocess.check_output(["/bin/ls", "-le", str(path)], text=True).splitlines()[1:]

            def assert_metadata(folder):
                self.assertEqual(subprocess.check_output(
                    ["/usr/bin/xattr", "-p", "com.example.backup-test", str(folder / "new file")]
                ).strip(), b"metadata")
                self.assertEqual(acl(folder / "new file"), acl(source / "new file"))

            sync(source, destination, False)
            self.assertFalse((destination / "new file").exists())
            self.assertEqual((destination / "modified").read_bytes(), b"old")
            sync(source, destination, True)
            self.assertEqual((destination / "modified").read_bytes(), b"updated")
            self.assertEqual((destination / "destination-only").read_bytes(), b"keep")
            self.assertEqual((destination / "new file").read_bytes(), b"new")
            self.assertEqual((destination / "symlink").readlink(), pathlib.Path("new file"))
            self.assertEqual((destination / "hardlink").stat().st_ino,
                             (destination / "new file").stat().st_ino)
            assert_metadata(destination)
            self.assertIn("Total transferred file size: 0 bytes", sync(source, destination, False))
            sync(destination, restored, True)
            self.assertEqual((restored / "modified").read_bytes(), b"updated")
            self.assertEqual((restored / "new file").read_bytes(), b"new")
            assert_metadata(restored)



    @unittest.skipUnless(sys.platform == "darwin", "macOS launch schedule regression")
    def test_noon_collision(self):
        """All four simultaneous jobs attempt and report, despite a copy wait,
        a missing volume and an SMTP failure. No real volumes or mail."""
        config = backup.read_json(ROOT / "system" / "rsync-backups.example.json")
        base = config["jobs"][0]
        jobs = [dict(base, id=key, name=name, weekdays=[1], hour=12, minute=0)
                for key, name in [("job-a", "Documents"), ("job-b", "Photos"),
                                  ("job-c", "Archive"), ("job-d", "TV Shows")]]
        config["jobs"] = jobs
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            src, dst = root / "src", root / "dst"
            src.mkdir()
            dst.mkdir()
            marker = root / "active"
            local = {"volumes": {j["destination"]: {} for j in jobs}, "smtp": {}}
            ctx = multiprocessing.get_context("fork")
            outcomes = ctx.Queue()
            original_preflight, original_command, original_email = backup.preflight, backup.command, backup.send_email
            def fake_preflight(job, *_):
                if job["id"] == "job-c":
                    raise backup.UnsafeVolume("simulated missing volume")
                return src, dst, "hfs", "apfs"
            copy_code = ("import os,time,sys;"
                         "fd=os.open(sys.argv[1],os.O_CREAT|os.O_EXCL|os.O_WRONLY);"
                         "os.close(fd);time.sleep(0.25);os.unlink(sys.argv[1]);"
                         "print('Number of regular files transferred: 0');"
                         "print('Total transferred file size: 0 bytes')")
            def fake_command(*_, **kw):
                return [sys.executable, "-c", copy_code, str(marker)]
            def fake_email(settings, subject, body):
                outcomes.put(("email", subject, None))
                if "TV Shows" in subject:
                    raise backup.smtplib.SMTPException("simulated mail failure")
            def work(job):
                backup.preflight = fake_preflight
                backup.command = fake_command
                backup.send_email = fake_email
                outcomes.put(("result", job["id"], backup.run_job(
                    job, config, local, apply=True, email=True, state=root / "state"
                )))
            processes = [ctx.Process(target=work, args=(j,)) for j in jobs]
            for process in processes:
                process.start()
            for process in processes:
                process.join(15)
                self.assertFalse(process.is_alive(), "concurrent job failed to finish")
                self.assertEqual(process.exitcode, 0)
            events = []
            for _ in range(8):
                try:
                    events.append(outcomes.get(timeout=3))
                except queue.Empty:
                    self.fail("a scheduled job did not record a result and email attempt")
            outcomes.close()
            results = {job: code for typ, job, code in events if typ == "result"}
            self.assertEqual(results, {"job-a": 0, "job-b": 0, "job-c": 1, "job-d": 2})
            self.assertEqual(len([event for event in events if event[0] == "email"]), 4)
            self.assertFalse(marker.exists())
            logs = list((root / "state" / "logs").glob("*.log"))
            self.assertEqual(len(logs), 4)
            self.assertTrue(all("rsync exited with status" not in log.read_text() for log in logs))

if __name__ == "__main__":
    unittest.main()
