"""Turn the local package into a Developer ID release. Run from the repository root."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import tempfile
import zipfile

APP = "UpTil"
CLI = "uptil"
BUNDLE = "com.zbiljic.uptil"
CLI_BUNDLE = "com.zbiljic.uptil-cli"
LICENSES = ["LICENSE"]
ENTITLEMENTS = Path(f"Resources/{APP}.entitlements")
NOTARY_KEY = ("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_PRIVATE_KEY_P8")


def run(*args, **options):
    try:
        return subprocess.check_output(args, text=True, **options).strip()
    except subprocess.CalledProcessError as error:
        # stapler and syspolicy_check explain failures on stdout.
        raise SystemExit(f"{error}\n{error.stdout}") from None


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def inspect_archive(archive, directory, version, build, signed=False):
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        require(len(entries) == len(set(source.namelist())), "Duplicate ZIP entries")
        for item in entries:
            name = item.filename
            require((name.startswith(f"{APP}.app/") or name in LICENSES)
                    and ".." not in Path(name).parts and "\\" not in name
                    and not stat.S_ISLNK(item.external_attr >> 16), f"Unexpected entry: {name}")
        for license_name in LICENSES:
            require(source.read(license_name).strip(), f"Empty {license_name}")
    run("ditto", "-x", "-k", archive, directory)
    app = directory / f"{APP}.app"
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    require(info["CFBundleIdentifier"] == BUNDLE and info["CFBundleExecutable"] == APP
            and info["CFBundleShortVersionString"] == version
            and info["CFBundleVersion"] == build and info["LSUIElement"] is True,
            "Unexpected application identity, version, build or menu bar setting")
    require(not (contents / "embedded.provisionprofile").exists(), "Unexpected profile")
    helper = contents / "Helpers" / CLI
    main = contents / "MacOS" / APP
    run("codesign", "--verify", "--deep", "--strict", app)
    for path in (main, helper):
        require(run("xcrun", "lipo", "-archs", path) == "arm64", f"Wrong architecture: {path}")
    for path in contents.rglob("*"):
        if path.is_file() and path not in (main, helper):
            require("Mach-O" not in run("/usr/bin/file", "-b", path), f"Unexpected code: {path}")
    # Xcode adds an application identifier to the ad hoc helper. Signing must drop it, because
    # Developer ID code cannot use it without a provisioning profile.
    helper_allowed = [{}] if signed else [{}, {"com.apple.application-identifier": CLI_BUNDLE}]
    for path, allowed in [(app, [plistlib.loads(ENTITLEMENTS.read_bytes())]), (helper, helper_allowed)]:
        raw = run("codesign", "--display", "--entitlements", "-", "--xml", path)
        actual = plistlib.loads(raw.encode()) if raw else {}
        require(actual in allowed and not actual.get("com.apple.security.get-task-allow"),
                f"Unexpected entitlements: {path}: {actual}")
    return app, helper


def check_signatures(app, helper, team):
    run("codesign", "--verify", "--deep", "--strict", app)
    for path, identifier in ((helper, CLI_BUNDLE), (app, BUNDLE)):
        details = run("codesign", "-dvvv", path, stderr=subprocess.STDOUT)
        require({f"TeamIdentifier={team}", f"Identifier={identifier}"} <= set(details.splitlines())
                and "Authority=Developer ID Application:" in details
                and "Timestamp=" in details and re.search(r"flags=.*\bruntime\b", details),
                f"Invalid Developer ID signature: {path}")


def sign(app, helper, team, work):
    if os.getenv("NOTARY_PROFILE"):
        auth = ["--keychain-profile", os.environ["NOTARY_PROFILE"]]
    else:
        # notarytool reads the key from a file. Keep it out of the environment of later tools.
        key = work / "AuthKey.p8"
        key.touch(mode=0o600)
        key.write_text(os.environ.pop("ASC_PRIVATE_KEY_P8") + "\n")
        auth = ["--key", key, "--key-id", os.environ["ASC_KEY_ID"],
                "--issuer", os.environ["ASC_ISSUER_ID"]]
    identities = run("security", "find-identity", "-v", "-p", "codesigning")
    matches = re.findall(r'\b([A-Fa-f0-9]{40}) "Developer ID Application: .* \('
                         + re.escape(team) + r'\)"', identities)
    require(len(matches) == 1, "Expected one valid Developer ID Application identity for this team")
    args = ["codesign", "--force", "--sign", matches[0], "--options", "runtime", "--timestamp"]
    # The ad hoc identifier contains a hash, so set one that stays the same between releases.
    run(*args, "--identifier", CLI_BUNDLE, helper)
    run(*args, "--entitlements", ENTITLEMENTS, app)
    check_signatures(app, helper, team)
    upload = work / "submit.zip"
    run("ditto", "-c", "-k", "--norsrc", "--keepParent", app, upload)
    result = subprocess.run(["xcrun", "notarytool", "submit", upload, *auth,
                             "--wait", "--timeout", "45m", "--output-format", "json"],
                            stdout=subprocess.PIPE, text=True)
    print(result.stdout, flush=True)
    response = json.loads(result.stdout or "{}")
    if result.returncode or response.get("status") != "Accepted":
        if response.get("id"):
            subprocess.run(["xcrun", "notarytool", "log", response["id"], *auth])
        raise SystemExit("Notarization did not complete successfully. Check submission history.")
    run("xcrun", "stapler", "staple", app)
    run("xcrun", "stapler", "validate", app)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["inspect", "sign", "verify"])
    mode = parser.parse_args().mode
    source = plistlib.loads(Path("Resources/Info.plist").read_bytes())
    version, build = source["CFBundleShortVersionString"], source["CFBundleVersion"]
    require(re.fullmatch(r"\d+\.\d+\.\d+", version), "Invalid version")
    name = f"{APP}-{version}-arm64.zip"
    team = os.getenv("APPLE_TEAM_ID", "")
    if mode != "inspect":
        require(re.fullmatch("[A-Z0-9]{10}", team), "Missing or invalid APPLE_TEAM_ID")
    output = Path("dist/signed")
    archive = (output if mode == "verify" else Path("dist")) / name
    if mode == "sign":
        missing = [name for name in NOTARY_KEY if not os.getenv(name)]
        require(os.getenv("NOTARY_PROFILE") or not missing,
                f"Set NOTARY_PROFILE, or the missing {', '.join(missing)}")
        # A failed run must not leave an older signed ZIP that still verifies.
        for stale in (output / name, output / (name + ".sha256")):
            stale.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        app, helper = inspect_archive(archive, work, version, build, mode == "verify")
        if mode == "sign":
            sign(app, helper, team, work)
            candidate = work / name
            run("ditto", "-c", "-k", "--norsrc", "--keepParent", app, candidate)
            run("/usr/bin/zip", "-j", "-q", candidate, *(work / item for item in LICENSES))
            output.mkdir(exist_ok=True)
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
            (output / name).write_bytes(candidate.read_bytes())
            (output / (name + ".sha256")).write_text(f"{digest}  {name}\n")
        elif mode == "verify":
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            require((output / (name + ".sha256")).read_text() == f"{digest}  {name}\n",
                    "Checksum mismatch")
            check_signatures(app, helper, team)
            run("xcrun", "stapler", "validate", app)
            run("syspolicy_check", "distribution", app)
            print(digest)


if __name__ == "__main__":
    main()
