# Rayfish Nix flake

Rayfish for x86_64/aarch64 Linux and Apple Silicon macOS, using nixpkgs unstable
and pinned inputs in `flake.lock`.

```sh
nix build
nix run . -- --help
```

Linux builds the CLI/daemon from source in release mode, with Rust
`target-cpu=native`, thin LTO, C `-march=native` (`-mcpu=native` on ARM), and
wire-compatible latency/throughput patches (`scripts/optimize-perf.py`). Its browser UI is available through
`ray gui`; there is no separate Linux desktop app. Build on the machine that
will run it: native binaries are not portable between different CPUs. Local
builds are preferred and binary substitution is disabled for this package.

macOS defaults to the upstream signed, notarized graphical app, including its
bundled CLI. Copy `result/Applications/Rayfish.app` to `/Applications`, launch
it, and approve its network extension. The app must live in `/Applications`
for Apple's extension registration; do not launch it directly in the Nix store.
This is a prebuilt app, **not** a native-optimized source build: a working
source-built GUI requires Xcode, Apple signing identities, and provisioning
profiles that cannot be supplied by a generic Nix flake.

`nix build .#cli` builds the native-optimized standalone CLI/daemon on either
platform. On macOS, choose either the app or the standalone daemon, not both.
This flake packages software only; it does not configure a system service.

## iPhone development build (Apple Silicon Mac)

This uses local Xcode, **not** a sandboxed Nix IPA build. You need full Xcode
selected with `xcode-select`, iOS platform support, a paid Apple Developer
membership, and a paired iPhone with Developer Mode enabled. The app supports
iOS 17+; its Control Center extension requires iOS 18+.

Prepare a new directory outside this repository with your own unique bundle ID:

```sh
IOS_BUNDLE_ID=com.example.rayfish nix run .#ios-build -- prepare ../rayfish-ios
nix run .#ios-build -- open ../rayfish-ios
```

`prepare` copies the pinned source, updates the bundle and App Group identifiers,
and generates the Xcode project. It refuses to overwrite an existing directory.
`open` installs the pinned Rust toolchain and iOS targets, then opens Xcode.
The generated Rust build phase retains the Nix tool paths; rerun `nix run` after
Nix garbage collection. Prepare a new directory when the upstream revision changes.

In Xcode, add your Apple account and choose your paid developer team for
**Rayfish**, **RayfishTunnel**, and **RayfishControls**. Ensure the provisioning
profiles include the upstream Network Extensions (Packet Tunnel) and App Groups
capabilities, with the shared group `group.<your-bundle-id>`. Select your iPhone
and use **Run** to build, install, and launch; approve adding the VPN configuration
on the phone. This is development signing, not an App Store/TestFlight upload.

Alternatively, after configuring signing, build without opening Xcode:

```sh
xcrun devicectl list devices
IOS_TEAM_ID=YOURTEAMID IOS_DEVICE=YOUR_IPHONE_UDID \
  nix run .#ios-build -- build ../rayfish-ios
```

This builds in `Release` mode by default (override with `IOS_CONFIGURATION=Debug`),
with thin LTO, `target-cpu=apple-a12`, and the same latency/MTU patches for the Rust core,
and does not install. The app is at
`../rayfish-ios/target/ios-device/Build/Products/Release-iphoneos/Rayfish.app`.
Use Xcode to install it, or `xcrun devicectl device install app --device UDID APP_PATH`.
Xcode, signing, and Rust/Cargo/Swift downloads run outside Nix's sandbox.

## iOS TestFlight CI (GitHub Actions)

`.github/workflows/ios-testflight.yml` builds, signs, and uploads a new
TestFlight build on `macos-15` on every commit pushed to `main`/`master` (and
via manual dispatch). Push runs skip cleanly until the variables and secrets
below are configured.

One-time Apple setup:

- **App IDs & App Group**: If you already configured signing in Xcode via
  `nix run .#ios-build -- open`, Xcode created these for you. Otherwise, in
  Apple Developer Portal create App Group `group.<your-bundle-id>` and register
  `<your-bundle-id>`, `<your-bundle-id>.tunnel`, and `<your-bundle-id>.controls`
  with **Network Extensions (Packet Tunnel)** and **App Groups**.
- **App Store Connect**: Create the iOS app record for `<your-bundle-id>`, add
  yourself to an **Internal Testing** group in TestFlight (no App Review;
  90-day builds), and create an **App Store Connect API Key** (`.p8`, Admin or
  App Manager role).
- **Apple Distribution `.p12`**: Export an existing one from Keychain Access, or
  mint one directly with your `.p8` key:
  ```sh
  ASC_API_KEY_ID=KEYID ASC_API_ISSUER_ID=ISSUER_UUID \
    python3 scripts/asc-profiles.py --key-path AuthKey_KEYID.p8 --create-cert dist.p12
  ```

Add to GitHub **Actions variables**:

- `IOS_BUNDLE_ID`, `IOS_TEAM_ID`
- `IOS_EXPORT_COMPLIANCE_CODE` *(optional — injected as `ITSEncryptionExportComplianceCode` in `App-Info.plist`)*

Add to GitHub **Actions secrets**:

- `APPLE_DIST_CERT_P12_BASE64`, `APPLE_DIST_CERT_PASSWORD`
- `ASC_API_KEY_P8_BASE64`, `ASC_API_KEY_ID`, `ASC_API_ISSUER_ID`

CI syncs the three `IOS_APP_STORE` provisioning profiles automatically via
`scripts/asc-profiles.py`, archives with `nix run .#ios-build -- archive`, and
uploads via `xcrun altool --upload-package`.

## Automated updates

GitHub Actions checks for new stable releases daily at 10:00 AM EST (15:00 UTC;
also runnable manually) and only updates when upstream publishes a new release.
When a new release is found, it updates `flake.nix` and `flake.lock`, builds and
smoke-tests the Linux CLI, opens an update PR, and enables squash auto-merge.
Every PR also runs the independent `Linux build` check, including upstream CLI
tests.

The updater uses the `RAYFISH_UPDATE_TOKEN` repository secret to open the update
PR so GitHub automatically triggers the `pull_request` check workflow (PRs
created with the default `GITHUB_TOKEN` do not trigger `pull_request` runs).

Configure the GitHub repository once:

- Add a `RAYFISH_UPDATE_TOKEN` Actions secret (fine-grained PAT scoped to this
  repository with **Contents: Read and write** and **Pull requests: Read and
  write**).
- Enable **Allow GitHub Actions to create and approve pull requests** in Actions settings.
- Enable **Allow auto-merge** and **Allow squash merging** in repository settings.
- Protect the default branch with a rule requiring pull requests and the
  **Linux build** status check. Do not require manual approvals for these updates
  if they should merge unattended. Auto-merge respects all branch rules; it does
  not bypass failing checks or required reviews. The check may need to run once
  before GitHub offers it in the required-checks picker.
