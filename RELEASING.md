# Releasing UpTil

Set the version and build number in `Resources/Info.plist`, then run
`mise run check`, the [checks before releasing](#checks-before-releasing), and
`mise run package`. This creates
`dist/UpTil-VERSION-arm64.zip` and its SHA-256 checksum for the GitHub
release tagged `vVERSION`. The ZIP includes the app and its bundled `uptil`
CLI for Apple silicon Macs running macOS 14 or later; Intel Macs are not
supported. `mise run package:clean` removes `dist`.

To release on GitHub, commit and push the release changes, then tag that
commit with the app version (for example, `0.1.0`):

```sh
git tag v0.1.0
git push origin v0.1.0
```

The [release workflow](.github/workflows/release.yml) checks the tag against
`Resources/Info.plist`, runs `mise run package`, and creates a draft release
with the ZIP, checksum, and a static installation description. It uses ad hoc
signing; no Apple Developer ID or signing secrets are needed, and the build is
not notarized. Review the draft and CI results, then click **Publish release**
on GitHub.

## Local checks

`mise run package:test` tests the release scripts offline. After
`mise run package`, `mise run package:inspect` checks the ad hoc package.

A real local submission needs a valid signing identity in your keychain and
these environment variables:

- APPLE_TEAM_ID for both signing and verifying.
- To notarize, either NOTARY_PROFILE, the name of a saved notarytool profile,
  or ASC_KEY_ID, ASC_ISSUER_ID and ASC_PRIVATE_KEY_P8 for an App Store Connect
  team key. ASC_PRIVATE_KEY_P8 holds the key itself, not a path to it.
  NOTARY_PROFILE wins if both are set.

```sh
export APPLE_TEAM_ID=YOURTEAMID NOTARY_PROFILE=mac-releases
mise run package:sign
```

This signs the package into `dist/signed` and verifies it. Signing first
removes any earlier signed ZIP of the same version. Only use dist/signed after
the task succeeds. If Apple times out, check notarytool history and the
submission log before resubmitting. A failed run must never be replaced with an
ad hoc ZIP.

## Release notes

The release description can be edited before or after publishing, on GitHub
or with the local task below. CI does not generate a change summary.

Write the complete release description in `dist/release-notes-v0.1.0.md`,
then update the existing release:

```sh
mise run release-notes v0.1.0 dist/release-notes-v0.1.0.md
```

This requires an authenticated `gh` CLI and replaces the full description,
so keep the installation and signing information in the file. It leaves
assets and the draft/published status unchanged.

## Checks before releasing

These live checks run against the development build:

- `scripts/verify-sleep-assertion` replaces any running UpTil and asks you to
  start a session, turn on **Keep display awake**, and stop it from the menu.
  It checks the power assertions of the exact process it launched.
- `scripts/verify-cli-session` (`mise run app:test-live`) checks CLI and MCP
  transitions, assertions, and cleanup. It refuses to run while UpTil is
  running, and its MCP client check needs Node.js and npm.
- `scripts/verify-mcp-interoperability` checks MCP discovery against a running
  app.

Also check by hand that:

- **+**, **−**, **Until**, **∞**, **Pause**, **Resume**, and **Stop** work;
- a short timer ends on its own;
- **Keep display awake** switches during a session;
- `pmset -g assertions` no longer lists UpTil after **Quit**.
