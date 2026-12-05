#!/usr/bin/env python3

from pathlib import Path
import re
import sys


def sub_required(path: Path, pattern: str, replacement: str, label: str, flags: int = 0) -> None:
    text = path.read_text(encoding="utf-8")
    updated, count = re.subn(pattern, replacement, text, flags=flags)
    if count == 0:
        raise SystemExit(f"Expected to patch {label} in {path}, but pattern did not match")
    path.write_text(updated, encoding="utf-8")


def strip_rust_otel(root: Path) -> None:
    startup = root / "src/cli/startup.rs"
    sub_required(
        startup,
        r'^[ \t]*#\[cfg\(feature = "otel"\)\]\n[ \t]*otel_provider: Option<opentelemetry_sdk::trace::SdkTracerProvider>,\n',
        "",
        "LogGuard otel_provider field",
        re.MULTILINE,
    )
    sub_required(
        startup,
        r'impl Drop for LogGuard \{\n[ \t]*fn drop\(&mut self\) \{\n[ \t]*#\[cfg\(feature = "otel"\)\]\n[ \t]*if let Some\(provider\) = self\.otel_provider\.take\(\) \{\n[ \t]*let _ = provider\.shutdown\(\);\n[ \t]*\}\n[ \t]*\}\n\}\n',
        "",
        "LogGuard Drop impl",
    )
    sub_required(
        startup,
        r'^[ \t]*#\[cfg\(feature = "otel"\)\]\n[ \t]*otel_provider: None,\n',
        "",
        "LogGuard otel_provider init",
        re.MULTILINE,
    )
    sub_required(
        startup,
        r'#\[cfg\(feature = "otel"\)\]\npub\(crate\) fn build_otel_layer<S>\([\s\S]*?\n\}\n\n/// No-op when the `otel` feature is disabled; the registry sees an inert layer\.\n#\[cfg\(not\(feature = "otel"\)\)\]\n',
        "",
        "build_otel_layer otel impl",
    )


def strip_ios_telemetry(root: Path) -> None:
    ios_dir = root / "ios"

    project_yml = ios_dir / "project.yml"
    sub_required(project_yml, r'^[ \t]*RAYFISH_SENTRY_DSN:.*\n', "", "RAYFISH_SENTRY_DSN", re.MULTILINE)
    sub_required(
        project_yml,
        r'^packages:\n(?:[ \t]+Sentry:\n(?:[ \t]+.*\n)+)',
        "",
        "Sentry package block",
        re.MULTILINE,
    )
    sub_required(project_yml, r'^[ \t]*- package: Sentry\n', "", "Sentry target dependency", re.MULTILINE)

    pkg_resolved = ios_dir / "Rayfish.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
    if pkg_resolved.exists():
        pkg_resolved.unlink()

    for plist_name in ("Support/App-Info.plist", "Support/Tunnel-Info.plist"):
        sub_required(
            ios_dir / plist_name,
            r'[ \t]*<key>RayfishSentryDSN</key>\n[ \t]*<string>\$\(RAYFISH_SENTRY_DSN\)</string>\n',
            "",
            "RayfishSentryDSN plist entry",
        )

    telemetry_file = ios_dir / "Shared/Telemetry.swift"
    if not telemetry_file.exists():
        raise SystemExit(f"Expected {telemetry_file} to exist")
    telemetry_file.unlink()

    sub_required(ios_dir / "Rayfish/RayfishApp.swift", r'^[ \t]*Telemetry\.apply\(\)\n', "", "RayfishApp Telemetry.apply", re.MULTILINE)
    sub_required(ios_dir / "Rayfish/Tunnel.swift", r'^[ \t]*Telemetry\.captureStartFailure\([^\n]*\)\n', "", "Tunnel Telemetry.captureStartFailure", re.MULTILINE)
    sub_required(ios_dir / "RayfishTunnel/PacketTunnelProvider.swift", r'^[ \t]*Telemetry\.apply\(\)\n', "", "PacketTunnelProvider Telemetry.apply", re.MULTILINE)
    sub_required(ios_dir / "RayfishTunnel/PacketTunnelProvider.swift", r'^[ \t]*Telemetry\.captureStartFailure\([^\n]*\)\n', "", "PacketTunnelProvider Telemetry.captureStartFailure", re.MULTILINE)
    sub_required(
        ios_dir / "RayfishTunnel/PacketTunnelProvider.swift",
        r"^[ \t]*// A toggle changed while starting went to the app's own node\.\n",
        "",
        "PacketTunnelProvider stale telemetry comment",
        re.MULTILINE,
    )

    sub_required(
        ios_dir / "Shared/Protocol.swift",
        r'^[ \t]*case reloadTelemetry\n[ \t]*case sendDiagnostics\n',
        "",
        "Protocol telemetry cases",
        re.MULTILINE,
    )
    sub_required(
        ios_dir / "Shared/NodeHost.swift",
        r'^[ \t]*case \.reloadTelemetry:\n[ \t]*Telemetry\.apply\(\)\n[ \t]*case \.sendDiagnostics:\n[ \t]*guard Telemetry\.sendDiagnostics\(node: node\) else \{ throw DiagnosticsError\.unavailable \}\n[ \t]*return Reply\(message: "Diagnostics sent"\)\n',
        "",
        "NodeHost telemetry cases",
        re.MULTILINE,
    )
    sub_required(
        ios_dir / "Shared/NodeHost.swift",
        r'\nenum DiagnosticsError: LocalizedError \{\n(?:[^\n]*\n)*?\}\n?',
        "\n",
        "DiagnosticsError",
    )

    sub_required(
        ios_dir / "Shared/AppGroup.swift",
        r"\n[ \t]*/// On unless the user turned it off\.\n[ \t]*static var crashReporting: Bool \{[\s\S]*?\n[ \t]*\}\n\n[ \t]*/// A random id that ties one install's reports together and nothing else\.\n[ \t]*static var installId: String \{[\s\S]*?\n[ \t]*\}\n",
        "\n",
        "AppGroup telemetry preferences",
    )

    you_view = ios_dir / "Rayfish/YouView.swift"
    sub_required(
        you_view,
        r'^[ \t]*@State private var crashReporting = Preferences\.crashReporting\n',
        "",
        "YouView crashReporting state",
        re.MULTILINE,
    )
    sub_required(
        you_view,
        r'[ \t]*Toggle\(isOn: \$crashReporting\) \{[\s\S]*?if crashReporting \{[\s\S]*?\.padding\(\.top, 8\)\n[ \t]*\}\n',
        "",
        "YouView crash reporting controls",
    )


def strip_android_telemetry(root: Path) -> None:
    android_dir = root / "android/app"
    kt_dir = android_dir / "src/main/java/xyz/rayfish/android"

    gradle = android_dir / "build.gradle.kts"
    sub_required(
        gradle,
        r'[ \t]*// Sentry client DSN[\s\S]*?buildConfigField\(\n[ \t]*"String",\n[ \t]*"SENTRY_DSN",\n[^\n]+\n[ \t]*\)\n',
        "",
        "Android SENTRY_DSN buildConfigField",
    )
    sub_required(
        gradle,
        r'^[ \t]*// Needed for the generated BuildConfig\.SENTRY_DSN constant above\.\n',
        "",
        "Android BuildConfig.SENTRY_DSN comment",
        re.MULTILINE,
    )
    sub_required(
        gradle,
        r'[ \t]*// Crash/error reporting\.[\s\S]*?implementation\("io\.sentry:sentry-android:[^"]+"\)\n',
        "",
        "Android sentry-android dependency",
    )

    manifest = android_dir / "src/main/AndroidManifest.xml"
    sub_required(
        manifest,
        r'[ \t]*<!-- Sentry initializes manually[\s\S]*?<provider\n[ \t]*android:name="io\.sentry\.android\.core\.SentryInitProvider"[\s\S]*?/>\n',
        "",
        "Android SentryInitProvider removal block",
    )

    for rel in ("Telemetry.kt", "PeriodicDiagnostics.kt", "ExitInfoReporter.kt"):
        target = kt_dir / rel
        if not target.exists():
            raise SystemExit(f"Expected {target} to exist")
        target.unlink()

    for path in kt_dir.rglob("*.kt"):
        text = path.read_text(encoding="utf-8")
        if "io.sentry.android.core.SentryLogcatAdapter" in text:
            path.write_text(
                text.replace("import io.sentry.android.core.SentryLogcatAdapter as Log", "import android.util.Log"),
                encoding="utf-8",
            )

    app_kt = kt_dir / "RayfishApplication.kt"
    sub_required(app_kt, r'^[ \t]*Telemetry\.apply\(this\)\n', "", "RayfishApplication Telemetry.apply", re.MULTILINE)
    sub_required(app_kt, r'^[ \t]*runCatching \{ ExitInfoReporter\.reportNewExits\(this\) \}\n', "", "RayfishApplication ExitInfoReporter", re.MULTILINE)

    vpn_kt = kt_dir / "RayfishVpnService.kt"
    sub_required(vpn_kt, r'^[ \t]*private var diagnosticsJob: Job\? = null\n', "", "RayfishVpnService diagnosticsJob field", re.MULTILINE)
    sub_required(vpn_kt, r'^[ \t]*diagnosticsJob = PeriodicDiagnostics\.start\(applicationContext\)\n', "", "RayfishVpnService PeriodicDiagnostics.start", re.MULTILINE)
    sub_required(vpn_kt, r'^[ \t]*diagnosticsJob\?\.cancel\(\)\n[ \t]*diagnosticsJob = null\n', "", "RayfishVpnService diagnosticsJob cancel", re.MULTILINE)

    node_holder = kt_dir / "NodeHolder.kt"
    sub_required(
        node_holder,
        r'^[ \t]*runCatching \{ Telemetry\.captureStartFailure\(context, t\) \}\n',
        "",
        "NodeHolder Telemetry.captureStartFailure",
        re.MULTILINE,
    )

    you_screen = kt_dir / "ui/screens/YouScreen.kt"
    sub_required(you_screen, r'^import xyz\.rayfish\.android\.Telemetry\n', "", "YouScreen Telemetry import", re.MULTILINE)
    sub_required(
        you_screen,
        r'[ \t]*var crashReporting by remember \{ mutableStateOf\(NodeHolder\.isCrashReportingEnabled\(context\)\) \}[\s\S]*?if \(crashReporting\) \{[\s\S]*?toast_diagnostics_unavailable\)\)\n[ \t]*\}\n[ \t]*\}, modifier = Modifier\.fillMaxWidth\(\)\)\n[ \t]*\}\n',
        "",
        "YouScreen crash reporting & diagnostics controls",
    )


def verify_clean(root: Path) -> None:
    forbidden = re.compile(
        r"sentry\.io|sentry-cocoa|sentry-android|SentrySDK|SentryLogcatAdapter|io\.sentry|"
        r"RAYFISH_SENTRY_DSN|RayfishSentryDSN|SENTRY_DSN|"
        r"OTEL_EXPORTER_OTLP|opentelemetry_otlp|opentelemetry_sdk|tracing_opentelemetry|"
        r"\b(Telemetry|PeriodicDiagnostics|ExitInfoReporter)\b"
    )
    leaks = []
    for base in (root / "src", root / "ios", root / "android/app"):
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part in {"Generated", "uniffi", "Rayfish.xcodeproj"} for part in rel.parts):
                continue
            if path.suffix not in {".rs", ".swift", ".kt", ".kts", ".yml", ".plist", ".entitlements", ".xml", ".sh"}:
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith(("//", "*", "/*", "<!--")) and not re.search(r"sentry\.io|sentry-cocoa|sentry-android|SENTRY_DSN|OTEL_EXPORTER_OTLP", stripped):
                    continue
                if forbidden.search(line):
                    leaks.append(f"{rel}:{lineno}: {stripped}")
    if leaks:
        raise SystemExit("Remaining telemetry references found:\n" + "\n".join(leaks))


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: strip-telemetry.py RAYFISH_SOURCE_DIR")
    root = Path(sys.argv[1])
    strip_rust_otel(root)
    strip_ios_telemetry(root)
    strip_android_telemetry(root)
    verify_clean(root)


if __name__ == "__main__":
    main()
