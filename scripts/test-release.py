"""Offline release tests. Run with python3 -IB scripts/test-release.py."""
import importlib.util
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location("release", Path(__file__).with_name("release.py"))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def test_reject_untrusted_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            archive = work / "bad.zip"
            with zipfile.ZipFile(archive, "w") as dest:
                dest.writestr(f"{release.APP}.app/../../unexpected", "bad")
            with self.assertRaisesRegex(SystemExit, "Unexpected entry"):
                release.inspect_archive(archive, work, "1.0.0", "1")

    def test_reject_other_build(self):
        info = {"CFBundleIdentifier": release.BUNDLE, "CFBundleExecutable": release.APP,
                "CFBundleShortVersionString": "1.0.0", "CFBundleVersion": "1", "LSUIElement": True}
        # The matching build gets past the identity check and fails on its missing signature.
        for build, message in [("2", "Unexpected application"), ("1", "codesign")]:
            with self.subTest(build=build), tempfile.TemporaryDirectory() as tmp:
                archive = Path(tmp) / "app.zip"
                with zipfile.ZipFile(archive, "w") as dest:
                    dest.writestr(f"{release.APP}.app/Contents/Info.plist", plistlib.dumps(info))
                    dest.writestr("LICENSE", "text")
                with self.assertRaisesRegex(SystemExit, message):
                    release.inspect_archive(archive, Path(tmp), "1.0.0", build)

    @patch.object(release, "run")
    def test_helper_entitlements(self, run):
        info = {"CFBundleIdentifier": release.BUNDLE, "CFBundleExecutable": release.APP,
                "CFBundleShortVersionString": "1.0.0", "CFBundleVersion": "1", "LSUIElement": True}
        from_xcode = {"com.apple.application-identifier": release.CLI_BUNDLE}
        for helper, signed, ok in [(from_xcode, False, True), (from_xcode, True, False), ({}, True, True),
                                   ({"com.apple.security.app-sandbox": True}, False, False)]:
            def fake(*args, helper=helper):
                if "--entitlements" in args:
                    return (plistlib.dumps(helper).decode() if args[-1].name == release.CLI
                            else release.ENTITLEMENTS.read_text())
                return "arm64" if "lipo" in args else ""
            run.side_effect = fake
            with self.subTest(helper=helper, signed=signed), tempfile.TemporaryDirectory() as tmp:
                contents = Path(tmp) / f"{release.APP}.app/Contents"
                contents.mkdir(parents=True)
                (contents / "Info.plist").write_bytes(plistlib.dumps(info))
                archive = Path(tmp) / "app.zip"
                with zipfile.ZipFile(archive, "w") as dest:
                    dest.writestr("LICENSE", "text")
                if ok:
                    release.inspect_archive(archive, Path(tmp), "1.0.0", "1", signed)
                else:
                    with self.assertRaisesRegex(SystemExit, "Unexpected entitlements"):
                        release.inspect_archive(archive, Path(tmp), "1.0.0", "1", signed)

    def test_failure_keeps_tool_output(self):
        # The error also quotes the command, so match text that only the output has.
        with self.assertRaisesRegex(SystemExit, "TICKET MISSING"):
            release.run("/bin/sh", "-c", "echo ticket missing | tr a-z A-Z; exit 70")

    @patch.dict(os.environ, {"APPLE_TEAM_ID": "0123456789"}, clear=True)
    @patch.object(sys, "argv", ["release.py", "sign"])
    @patch.object(release, "inspect_archive", side_effect=SystemExit("bad package"))
    def test_old_output_and_missing_settings(self, inspect):
        with tempfile.TemporaryDirectory() as tmp:
            self.addCleanup(os.chdir, os.getcwd())
            os.chdir(tmp)
            Path("Resources").mkdir()
            Path("Resources/Info.plist").write_bytes(plistlib.dumps(
                {"CFBundleShortVersionString": "1.0.0", "CFBundleVersion": "1"}))
            signed = Path("dist/signed")
            signed.mkdir(parents=True)
            for suffix in ("", ".sha256"):
                (signed / f"{release.APP}-1.0.0-arm64.zip{suffix}").write_text("old")
            os.environ["ASC_KEY_ID"] = "key"
            with self.assertRaisesRegex(SystemExit, "missing ASC_ISSUER_ID, ASC_PRIVATE_KEY_P8$"):
                release.main()
            self.assertEqual(len(list(signed.iterdir())), 2)
            os.environ.update(ASC_ISSUER_ID="issuer", ASC_PRIVATE_KEY_P8="secret")
            with self.assertRaisesRegex(SystemExit, "bad package"):
                release.main()
            self.assertEqual(list(signed.iterdir()), [])

    @patch.dict(os.environ, {"ASC_KEY_ID": "key", "ASC_ISSUER_ID": "issuer",
                             "ASC_PRIVATE_KEY_P8": "line 1\nline 2"}, clear=True)
    @patch.object(release, "check_signatures")
    @patch.object(release, "run")
    @patch.object(subprocess, "run")
    def test_key_from_environment(self, submit, run, check):
        run.return_value = '1) ' + 'F' * 40 + ' "Developer ID Application: Test (0123456789)"'
        submit.return_value = subprocess.CompletedProcess([], 0, '{"status":"Accepted"}')
        with tempfile.TemporaryDirectory() as tmp:
            release.sign(Path("app"), Path("helper"), "0123456789", Path(tmp))
            key = Path(tmp) / "AuthKey.p8"
            self.assertEqual(key.read_text(), "line 1\nline 2\n")
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            command = submit.call_args.args[0]
            self.assertEqual(command[4:10], ["--key", key, "--key-id", "key", "--issuer", "issuer"])
        self.assertNotIn("ASC_PRIVATE_KEY_P8", os.environ)

    @patch.dict(os.environ, NOTARY_PROFILE="fixture")
    @patch.object(release, "check_signatures")
    @patch.object(release, "run")
    @patch.object(subprocess, "run")
    def test_apple_status(self, submit, run, check):
        run.return_value = '1) ' + 'F' * 40 + ' "Developer ID Application: Test (0123456789)"'
        for status, code in [("Invalid", 0), ("In Progress", 1), ("Accepted", 1), ("Accepted", 0)]:
            with self.subTest(status=status, code=code):
                run.reset_mock()
                submit.return_value = subprocess.CompletedProcess([], code,
                    '{"id":"fixture","status":"' + status + '"}')
                args = (Path("app"), Path("helper"), "0123456789", Path("work"))
                if status == "Accepted" and code == 0:
                    release.sign(*args)
                    run.assert_called_with("xcrun", "stapler", "validate", args[0])
                else:
                    with self.assertRaisesRegex(SystemExit, "Notarization"):
                        release.sign(*args)
                    self.assertFalse(any("stapler" in call.args for call in run.call_args_list))
                signatures = [c.args[-1] for c in run.call_args_list if c.args[0] == "codesign"]
                self.assertEqual(signatures, [args[1], args[0]])

    @patch.object(subprocess, "check_output")
    def test_signature_checks(self, output):
        team = "0123456789"
        lines = [f"Identifier={release.BUNDLE}", f"Identifier={release.CLI_BUNDLE}",
                 f"TeamIdentifier={team}", "Authority=Developer ID Application: Test",
                 "Timestamp=Today", "CodeDirectory flags=0x10000(runtime)"]
        output.return_value = "\n".join(lines)
        release.check_signatures("app", "helper", team)
        for missing in lines:
            output.return_value = "\n".join(line for line in lines if line != missing)
            with self.assertRaisesRegex(SystemExit, "Invalid Developer ID"):
                release.check_signatures("app", "helper", team)


if __name__ == "__main__":
    unittest.main()
