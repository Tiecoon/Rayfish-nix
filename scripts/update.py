#!/usr/bin/env python3
"""Refresh the release, DMG checksums, flake lock, and Cargo vendor hash."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.request

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--check",
    action="store_true",
    help="Only check whether upstream has a new release and exit.",
)
parser.add_argument(
    "--force",
    action="store_true",
    help="Refresh flake inputs and Cargo vendor hash even if already on the latest release.",
)
args = parser.parse_args()

headers = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "rayfish-nix-updater",
}
if token := os.environ.get("GH_TOKEN"):
    headers["Authorization"] = f"Bearer {token}"

request = urllib.request.Request(
    "https://api.github.com/repos/rayfish/rayfish/releases/latest",
    headers=headers,
)
with urllib.request.urlopen(request, timeout=30) as response:
    release = json.load(response)
tag = release["tag_name"]
if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
    raise SystemExit(f"Unexpected release tag: {tag}")
version = tag[1:]

path = Path("flake.nix")
source = path.read_text()
current_match = re.search(r"github:rayfish/rayfish/(v\d+\.\d+\.\d+)", source)
if not current_match:
    raise SystemExit("Could not find pinned Rayfish release tag in flake.nix")
current_tag = current_match[1]
update_needed = tag != current_tag

if github_output := os.environ.get("GITHUB_OUTPUT"):
    with Path(github_output).open("a") as output:
        output.write(f"update_needed={'true' if update_needed else 'false'}\n")
        output.write(f"current_tag={current_tag}\n")
        output.write(f"latest_tag={tag}\n")

if update_needed:
    print(f"New Rayfish release available: {current_tag} -> {tag}")
else:
    print(f"Already up to date at {current_tag}")

if args.check or (not update_needed and not args.force):
    raise SystemExit(0)

def replace_once(text: str, pattern: str, replacement: str, label: str) -> str:
    updated, count = re.subn(pattern, replacement, text, count=1)
    if count != 1:
        raise SystemExit(f"Could not update {label} in flake.nix")
    return updated


assets = {asset["name"]: asset for asset in release["assets"]}
asset_name = f"Rayfish-{version}-arm64.dmg"
asset = assets.get(asset_name)
digest = asset.get("digest") if asset else None
if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
    raise SystemExit(f"Missing SHA-256 digest for {asset_name}")
source = replace_once(source, r"github:rayfish/rayfish/v[\d.]+", f"github:rayfish/rayfish/{tag}", "rayfish input URL")
source = replace_once(source, r'version = "[\d.]+";', f'version = "{version}";', "package version")
source = replace_once(source, r'hash = "sha256:[0-9a-f]{64}";', f'hash = "{digest}";', "DMG hash")
# Force the vendor fetcher to report the new content hash, even if nixpkgs
# changed its vendoring implementation without an upstream release.
source = replace_once(source, r'cargoHash = "[^"]+";', 'cargoHash = "sha256-' + "A" * 43 + '=";', "placeholder cargoHash")
path.write_text(source)
subprocess.run(["nix", "flake", "update"], check=True)
result = subprocess.run(
    ["nix", "build", ".#cli.cargoDeps", "--no-link"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
)
print(result.stdout)
match = re.search(r"got:\s+(sha256-[A-Za-z0-9+/]{43}=)", result.stdout)
if result.returncode == 0 or not match:
    raise SystemExit("Expected a Cargo vendor hash mismatch; inspect the build log")
path.write_text(replace_once(source, r'cargoHash = "[^"]+";', f'cargoHash = "{match[1]}";', "cargoHash"))
