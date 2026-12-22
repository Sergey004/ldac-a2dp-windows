#!/usr/bin/env python3
"""Run in the repo root: the package installer for Windows 10 + the LdacAudio endpoint driver."""
import pathlib, sys

def patch(path, edits):
    p = pathlib.Path(path)
    s = p.read_bytes().decode("utf-8-sig" if path.endswith(".ps1") else "utf-8").replace("\r\n", "\n")
    for old, new in edits:
        if new in s:
            continue  # already applied
        if s.count(old) != 1:
            sys.exit(f"{path}: expected one match for {old!r}")
        s = s.replace(old, new)
    p.write_bytes(("\ufeff" if path.endswith(".ps1") else "").encode("utf-8") + s.replace("\n", "\r\n").encode("utf-8"))

patch("installer/install.ps1", [
    ('if ($build -lt 22621) { throw "Windows 11 22H2 or later is required (ACX 1.1); this is build $build." }',
     'if ($build -lt 19041) { throw "Windows 10 2004 (build 19041) or later is required; this is build $build." }'),
    ("# 259: added, but no device took it (headphones not paired yet, or already on this version)\n",
     "# 259: added, but no device took it (headphones not paired yet, or already on this version)\n"
     "$audioInf = Join-Path $src 'driver\\audio\\LdacAudio.inf'\n"
     "if (Test-Path $audioInf) {\n"
     "    Step 'Installing the audio endpoint driver'\n"
     "    Write-Host ((pnputil /add-driver $audioInf /install | Out-String).Trim())\n"
     "}\n"),
])

patch("installer/uninstall.ps1", [
    ("'(?i)ldaca2dp\\.inf'", "'(?i)(ldaca2dp|ldacaudio)\\.inf'"),
])

patch("tools/package/make-package.ps1", [
    ("Step 'Settings utility (self-contained single exe)'\n",
     "Step 'Audio endpoint driver (Release)'\n"
     "Run cmd.exe @('/c', \"`\"$root\\tools\\vsenv.cmd`\" && msbuild `\"$root\\driver\\ra\\driver\\oa2dpaudio\\LdacAudio.vcxproj`\" -nologo -v:minimal -p:Configuration=Release -p:Platform=x64\")\n"
     "if (-not $NoSign) {\n"
     "    & powershell -NoProfile -ExecutionPolicy Bypass -File \"$root\\tools\\stand\\sign-audio.ps1\" -Configuration Release\n"
     "    if ($LASTEXITCODE -ne 0) { throw 'sign-audio.ps1 failed' }\n"
     "}\n\n"
     "Step 'Settings utility (self-contained single exe)'\n"),
    ("Copy-Item \"$root\\build\\ldacsvc.exe\" $out\n",
     "$aud = Join-Path $root 'build\\LdacAudio\\Release\\LdacAudio'\n"
     "New-Item -ItemType Directory -Force -Path \"$out\\driver\\audio\" | Out-Null\n"
     "foreach ($f in 'LdacAudio.inf', 'LdacAudio.sys', 'ldacaudio.cat') {\n"
     "    if (Test-Path \"$aud\\$f\") { Copy-Item \"$aud\\$f\" \"$out\\driver\\audio\" } else { throw \"LdacAudio: $f is missing\" }\n"
     "}\n"
     "Copy-Item \"$root\\build\\ldacsvc.exe\" $out\n"),
])
print("OK")