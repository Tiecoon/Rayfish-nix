# Invoked by the flake's ios-build app, with pinned source/toolchain variables.
set -euo pipefail

usage() {
    echo 'Usage: nix run .#ios-build -- prepare|open|build|archive DIRECTORY' >&2
    echo 'prepare: IOS_BUNDLE_ID; build: IOS_TEAM_ID, IOS_DEVICE; archive: IOS_TEAM_ID, IOS_PROFILES_JSON.' >&2
    exit 1
}
[[ $# == 2 ]] || usage
mode=$1
work=$2
case "$mode" in prepare|open|build|archive) ;; *) usage ;; esac

if [[ "$mode" == prepare ]]; then
    : "${IOS_BUNDLE_ID:?Set a unique bundle ID, e.g. com.example.rayfish}"
    if [[ ! "$IOS_BUNDLE_ID" =~ ^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$ ]]; then
        echo 'IOS_BUNDLE_ID must be a reverse-DNS identifier.' >&2
        exit 1
    fi
    if [[ -e "$work" ]]; then
        echo "Refusing to overwrite existing path: $work" >&2
        exit 1
    fi
    mkdir -p "$work"
    cp -R "$RAYFISH_SOURCE/." "$work/"
    chmod -R u+w "$work"
    # Keep the app, both extensions, shared storage and device installer aligned.
    python3 - "$work/ios" "$IOS_BUNDLE_ID" "$PATH" "$RUSTUP_TOOLCHAIN" \
        "${IOS_EXPORT_COMPLIANCE_CODE:-}" <<'PY'
from pathlib import Path
import plistlib
import shlex
import sys

ios_dir, bundle_id, nix_path, rust_toolchain, compliance_code = sys.argv[1:6]
ios_dir = Path(ios_dir)

for path in ios_dir.rglob("*"):
    if path.suffix in {".swift", ".yml", ".plist", ".entitlements", ".sh", ".pbxproj"}:
        text = path.read_text()
        if "xyz.rayfish.ios" in text:
            path.write_text(text.replace("xyz.rayfish.ios", bundle_id))

app_plist = ios_dir / "Support/App-Info.plist"
with app_plist.open("rb") as f:
    data = plistlib.load(f)
# Portrait-only iPhone app: opt out of iPad multitasking to satisfy App Store validation.
data["UIRequiresFullScreen"] = True
if compliance_code:
    data["ITSEncryptionExportComplianceCode"] = compliance_code
else:
    # Upstream sets ITSAppUsesNonExemptEncryption=true without a compliance code,
    # which App Store Connect rejects (409) on upload. Omit it so ASC prompts in UI.
    data.pop("ITSAppUsesNonExemptEncryption", None)
    data.pop("ITSEncryptionExportComplianceCode", None)
with app_plist.open("wb") as f:
    plistlib.dump(data, f, fmt=plistlib.FMT_XML, sort_keys=False)

# Xcode build phases reset PATH; keep Nix's rustup available even from Finder.
# Also enable thin LTO and Apple A12+ instructions (iOS 17's minimum hardware,
# adding ARMv8.1 LSE atomics and crypto extensions). Keep panic=unwind for UniFFI.
script = ios_dir / "build-rust.sh"
text = script.read_text()
old_path = 'export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:$PATH"'
if old_path not in text:
    raise SystemExit(f"Expected PATH export in {script}")
text = text.replace(
    old_path,
    'export PATH=' + shlex.quote(nix_path)
    + '\nexport RUSTUP_TOOLCHAIN=' + shlex.quote(rust_toolchain)
    + '\nexport CARGO_PROFILE_RELEASE_LTO=thin'
    + '\nexport CARGO_TARGET_AARCH64_APPLE_IOS_RUSTFLAGS="${CARGO_TARGET_AARCH64_APPLE_IOS_RUSTFLAGS:--C target-cpu=apple-a12}"'
    + '\nexport CARGO_TARGET_AARCH64_APPLE_IOS_SIM_RUSTFLAGS="${CARGO_TARGET_AARCH64_APPLE_IOS_SIM_RUSTFLAGS:--C target-cpu=apple-a12}"',
    1,
)
script.write_text(text)
PY
    printf '%s\n' "$RAYFISH_REV" > "$work/.rayfish-nix-revision"
fi

if [[ ! -f "$work/.rayfish-nix-revision" ]] || [[ "$(cat "$work/.rayfish-nix-revision")" != "$RAYFISH_REV" ]]; then
    echo 'Use prepare with a new directory for this pinned Rayfish revision.' >&2
    exit 1
fi
work=$(realpath "$work")
if [[ "$mode" == prepare ]]; then
    xcodegen generate --spec "$work/ios/project.yml" --project "$work/ios"
    echo "Prepared $work. Next: nix run .#ios-build -- open \"$work\""
    exit 0
fi

# The Apple SDK/compiler and signing keychain must come from local full Xcode.
xcrun --sdk iphoneos --show-sdk-path >/dev/null

if [[ "$mode" == archive ]]; then
    : "${IOS_TEAM_ID:?Set your Apple Developer team ID}"
    : "${IOS_PROFILES_JSON:?Set path to the App Store Connect profile manifest JSON}"

    rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --target aarch64-apple-ios

    archive_dir="$work/target/ios-archive"
    archive_path="$archive_dir/Rayfish.xcarchive"
    export_path="$work/target/ios-export"
    export_options="$archive_dir/ExportOptions.plist"
    rm -rf "$archive_dir" "$export_path"
    mkdir -p "$archive_dir" "$export_path"

    build_number=$(python3 - "$work/ios/project.yml" "$IOS_PROFILES_JSON" "$IOS_TEAM_ID" \
        "${IOS_BUILD_NUMBER:-}" "$export_options" <<'PY'
import json
from pathlib import Path
import plistlib
import re
import sys

project_yml, manifest_path, team_id, build_number, export_options_path = sys.argv[1:6]
manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
profiles = manifest["profiles"]
signing_id = manifest["certificate_sha1"]
build_number = build_number or manifest["next_build_number"]

orig = Path(project_yml + ".orig")
if not orig.exists():
    orig.write_text(Path(project_yml).read_text(encoding="utf-8"), encoding="utf-8")
lines = []
for line in orig.read_text(encoding="utf-8").splitlines():
    lines.append(line)
    m = re.match(r'^([ \t]+)PRODUCT_BUNDLE_IDENTIFIER:[ \t]*(\S+)[ \t]*$', line)
    if m and (bid := m.group(2).strip('"\'')) in profiles:
        indent = m.group(1)
        lines.extend([
            f'{indent}CODE_SIGN_STYLE: Manual',
            f'{indent}DEVELOPMENT_TEAM: {json.dumps(team_id)}',
            f'{indent}CODE_SIGN_IDENTITY: {json.dumps(signing_id)}',
            f'{indent}PROVISIONING_PROFILE_SPECIFIER: {json.dumps(profiles[bid])}',
        ])
Path(project_yml).write_text("\n".join(lines) + "\n", encoding="utf-8")

with Path(export_options_path).open("wb") as f:
    plistlib.dump({
        "method": "app-store-connect",
        "destination": "export",
        "signingStyle": "manual",
        "signingCertificate": "Apple Distribution",
        "teamID": team_id,
        "uploadSymbols": True,
        "provisioningProfiles": profiles,
    }, f, fmt=plistlib.FMT_XML, sort_keys=False)

print(build_number)
PY
    )

    xcodegen generate --spec "$work/ios/project.yml" --project "$work/ios"
    PLATFORM_NAME=iphoneos IPHONEOS_DEPLOYMENT_TARGET=17.0 "$work/ios/build-rust.sh"

    xcodebuild archive \
        -project "$work/ios/Rayfish.xcodeproj" -scheme Rayfish \
        -configuration Release -destination 'generic/platform=iOS' \
        -archivePath "$archive_path" -derivedDataPath "$work/target/ios-archive-derived" \
        MARKETING_VERSION="$RAYFISH_VERSION" CURRENT_PROJECT_VERSION="$build_number" \
        RAYFISH_GIT_SHA="$RAYFISH_REV"

    xcodebuild -exportArchive \
        -archivePath "$archive_path" -exportPath "$export_path" \
        -exportOptionsPlist "$export_options"

    echo "Exported $export_path/Rayfish.ipa (version $RAYFISH_VERSION, build $build_number)"
    exit 0
fi

if [[ "$mode" == build ]]; then
    : "${IOS_TEAM_ID:?Set your Apple Developer team ID}"
    : "${IOS_DEVICE:?Set the paired iPhone UDID from xcrun devicectl list devices}"
fi

rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal \
    --target aarch64-apple-ios --target aarch64-apple-ios-sim
if [[ "$mode" == open ]]; then
    developer_dir=$(xcode-select -p)
    /usr/bin/open -a "$developer_dir/../.." "$work/ios/Rayfish.xcodeproj"
    exit 0
fi

config=${IOS_CONFIGURATION:-Release}
xcodebuild -project "$work/ios/Rayfish.xcodeproj" -scheme Rayfish \
    -configuration "$config" -destination "id=$IOS_DEVICE" \
    -derivedDataPath "$work/target/ios-device" -allowProvisioningUpdates \
    CODE_SIGN_STYLE=Automatic DEVELOPMENT_TEAM="$IOS_TEAM_ID" \
    RAYFISH_GIT_SHA="$RAYFISH_REV" build
echo "Built $work/target/ios-device/Build/Products/${config}-iphoneos/Rayfish.app"
echo 'Install and launch using Xcode, or xcrun devicectl device install app.'
