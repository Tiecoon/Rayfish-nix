#!/usr/bin/env python3
"""Fetch or create App Store provisioning profiles and app metadata via App Store Connect API."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ASC_BASE = "https://api.appstoreconnect.apple.com"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def der_ecdsa_to_p1363(der: bytes) -> bytes:
    """Convert an ASN.1 DER ECDSA P-256 signature to 64-byte raw (r || s)."""
    i = 0

    def read_len() -> int:
        nonlocal i
        n = der[i]
        i += 1
        if n < 0x80:
            return n
        k = n & 0x7F
        val = int.from_bytes(der[i : i + k], "big")
        i += k
        return val

    if der[i] != 0x30:
        raise ValueError("Expected DER SEQUENCE")
    i += 1
    seq_len = read_len()
    end = i + seq_len
    out = []
    for _ in range(2):
        if der[i] != 0x02:
            raise ValueError("Expected DER INTEGER")
        i += 1
        n = read_len()
        coord = der[i : i + n].lstrip(b"\x00")
        i += n
        if len(coord) > 32:
            raise ValueError("ECDSA coordinate exceeds 32 bytes")
        out.append(coord.rjust(32, b"\x00"))
    if i != end or end != len(der):
        raise ValueError("Malformed DER signature")
    return out[0] + out[1]


def make_jwt(key_id: str, issuer_id: str, key_path: Path) -> str:
    now = int(time.time())
    header = b64url(json.dumps({"alg": "ES256", "kid": key_id, "typ": "JWT"}, separators=(",", ":")).encode())
    payload = b64url(json.dumps(
        {"iss": issuer_id, "iat": now - 30, "exp": now + 1140, "aud": "appstoreconnect-v1"},
        separators=(",", ":"),
    ).encode())
    signing_input = f"{header}.{payload}".encode("ascii")
    proc = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
        input=signing_input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"openssl JWT sign failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return f"{header}.{payload}.{b64url(der_ecdsa_to_p1363(proc.stdout))}"


def asc_request(token: str, method: str, url: str, body: dict | None = None) -> dict:
    if not url.startswith("https://"):
        url = f"{ASC_BASE}{url}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", "replace")
        raise SystemExit(f"ASC {method} {url} failed ({exc.code}): {err}") from exc


def asc_list(token: str, path: str, params: dict[str, str]) -> list[dict]:
    url = f"{path}?{urllib.parse.urlencode(params)}"
    items: list[dict] = []
    while url:
        resp = asc_request(token, "GET", url)
        items.extend(resp.get("data") or [])
        url = (resp.get("links") or {}).get("next") or ""
    return items


def parse_pem_ders(pem: str) -> list[bytes]:
    return [
        base64.b64decode(re.sub(r"\s+", "", b))
        for b in re.findall(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", pem, re.DOTALL)
    ]


def create_distribution_cert(token: str, out_p12: Path) -> None:
    """Create an Apple Distribution cert via ASC API and export it as a .p12."""
    openssl = "/usr/bin/openssl" if Path("/usr/bin/openssl").exists() else "openssl"
    password = secrets.token_hex(16)
    with tempfile.TemporaryDirectory() as tmp:
        key_file, csr_file, cer_file = Path(tmp) / "dist.key", Path(tmp) / "dist.csr", Path(tmp) / "dist.cer"
        subprocess.run([openssl, "genrsa", "-out", str(key_file), "2048"], check=True, stderr=subprocess.DEVNULL)
        subprocess.run([openssl, "req", "-new", "-key", str(key_file), "-subj", "/CN=Rayfish CI Distribution", "-out", str(csr_file)], check=True)
        resp = asc_request(token, "POST", "/v1/certificates", {
            "data": {
                "type": "certificates",
                "attributes": {
                    "certificateType": "DISTRIBUTION",
                    "csrContent": csr_file.read_text(encoding="utf-8"),
                },
            }
        })["data"]
        cer_file.write_bytes(base64.b64decode(resp["attributes"]["certificateContent"]))
        pem_file = Path(tmp) / "dist.pem"
        subprocess.run([openssl, "x509", "-inform", "DER", "-in", str(cer_file), "-out", str(pem_file)], check=True)
        out_p12.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [openssl, "pkcs12", "-export", "-inkey", str(key_file), "-in", str(pem_file), "-out", str(out_p12), "-passout", f"pass:{password}"],
            check=True,
        )
    os.chmod(out_p12, 0o600)
    print(f"Created Apple Distribution cert ({resp['id']}) -> {out_p12}")
    print(f"APPLE_DIST_CERT_PASSWORD={password}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--key-id", default=os.environ.get("ASC_API_KEY_ID"))
    p.add_argument("--issuer-id", default=os.environ.get("ASC_API_ISSUER_ID"))
    p.add_argument("--key-path", required=True, type=Path)
    p.add_argument("--create-cert", type=Path, metavar="OUT_P12", help="Create an Apple Distribution cert and export to OUT_P12")
    p.add_argument("--cert-pem", type=Path)
    p.add_argument("--bundle-id", default=os.environ.get("IOS_BUNDLE_ID"))
    p.add_argument("--marketing-version")
    p.add_argument("--profiles-dir", type=Path, default=Path.home() / "Library/MobileDevice/Provisioning Profiles")
    p.add_argument("--output-json", type=Path)
    args = p.parse_args()

    if not (args.key_id and args.issuer_id):
        raise SystemExit("Require ASC_API_KEY_ID and ASC_API_ISSUER_ID")

    token = make_jwt(args.key_id, args.issuer_id, args.key_path)
    if args.create_cert:
        create_distribution_cert(token, args.create_cert)
        return

    if not (args.bundle_id and args.cert_pem and args.marketing_version and args.output_json):
        raise SystemExit("Require --bundle-id/IOS_BUNDLE_ID, --cert-pem, --marketing-version, and --output-json")

    # Match the imported Apple Distribution certificate by exact DER bytes.
    local_ders = set(parse_pem_ders(args.cert_pem.read_text(encoding="utf-8")))
    certs = asc_list(token, "/v1/certificates", {"filter[certificateType]": "DISTRIBUTION,IOS_DISTRIBUTION", "limit": "200"})
    cert_id, cert_sha1 = None, None
    for cert in certs:
        der = base64.b64decode(cert["attributes"]["certificateContent"])
        if der in local_ders:
            cert_id = cert["id"]
            cert_sha1 = hashlib.sha1(der).hexdigest().upper()
            break
    if not cert_id:
        raise SystemExit("Imported Apple Distribution certificate not found in App Store Connect")

    # Resolve the three explicit App IDs (app, tunnel, controls).
    required = [args.bundle_id, f"{args.bundle_id}.tunnel", f"{args.bundle_id}.controls"]
    found_ids = {
        item["attributes"]["identifier"]: item["id"]
        for item in asc_list(token, "/v1/bundleIds", {"filter[platform]": "IOS", "filter[identifier]": args.bundle_id, "limit": "200"})
    }
    missing = [b for b in required if b not in found_ids]
    if missing:
        raise SystemExit("Missing App ID(s) in Apple Developer Portal: " + ", ".join(missing))

    # Resolve the App Store Connect app ID and next build number for this version.
    apps = asc_list(token, "/v1/apps", {"filter[bundleId]": args.bundle_id, "limit": "50"})
    apple_id = next((a["id"] for a in apps if a["attributes"]["bundleId"] == args.bundle_id), None)
    if not apple_id:
        raise SystemExit(f"No App Store Connect app record found for {args.bundle_id}")

    builds = asc_list(token, "/v1/builds", {
        "filter[app]": apple_id,
        "filter[preReleaseVersion.version]": args.marketing_version,
        "fields[builds]": "version",
        "limit": "200",
    })
    highest = max((int(v) for b in builds if (v := str(b["attributes"].get("version", "")).strip()).isdigit()), default=0)

    # Reuse or create active IOS_APP_STORE profiles bound to this certificate.
    existing = asc_list(token, "/v1/profiles", {
        "filter[profileType]": "IOS_APP_STORE",
        "include": "bundleId,certificates",
        "limit": "200",
    })
    min_exp = datetime.now(timezone.utc) + timedelta(hours=24)
    args.profiles_dir.mkdir(parents=True, exist_ok=True)
    profiles: dict[str, str] = {}

    for bid in required:
        bid_id = found_ids[bid]
        name = f"CI AppStore {bid}"
        valid = [
            prof for prof in existing
            if prof["attributes"].get("profileState") == "ACTIVE"
            and ((prof["relationships"].get("bundleId") or {}).get("data") or {}).get("id") == bid_id
            and cert_id in {c["id"] for c in ((prof["relationships"].get("certificates") or {}).get("data") or [])}
            and datetime.fromisoformat(prof["attributes"]["expirationDate"]) > min_exp
        ]
        selected = next((p for p in valid if p["attributes"]["name"] == name), valid[0] if valid else None)
        if selected is None:
            for stale in existing:
                if stale["attributes"].get("name") == name:
                    asc_request(token, "DELETE", f"/v1/profiles/{stale['id']}")
            selected = asc_request(token, "POST", "/v1/profiles", {
                "data": {
                    "type": "profiles",
                    "attributes": {"name": name, "profileType": "IOS_APP_STORE"},
                    "relationships": {
                        "bundleId": {"data": {"type": "bundleIds", "id": bid_id}},
                        "certificates": {"data": [{"type": "certificates", "id": cert_id}]},
                    },
                }
            })["data"]
            print(f"Created profile: {name}", file=sys.stderr)
        else:
            print(f"Reusing profile: {selected['attributes']['name']}", file=sys.stderr)

        attrs = selected["attributes"]
        (args.profiles_dir / f"{attrs['uuid']}.mobileprovision").write_bytes(base64.b64decode(attrs["profileContent"]))
        profiles[bid] = attrs["name"]

    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps({
        "apple_id": apple_id,
        "bundle_id": args.bundle_id,
        "certificate_sha1": cert_sha1,
        "next_build_number": str(highest + 1),
        "profiles": profiles,
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
