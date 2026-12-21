#!/usr/bin/env python3
r"""Run in the root of a clean ldac-a2dp-windows clone:
   python win10_patch.py        (finds the paired headphones itself)
Removes ACX (no audio endpoint; feed the service via --source loopback)."""
import re, sys, pathlib, subprocess

def detect():
    """Paired A2DP sinks: (name, most specific hardware ID)."""
    ps = r"""[Console]::OutputEncoding = [Text.Encoding]::UTF8
Get-PnpDevice -PresentOnly | Where-Object InstanceId -like 'BTHENUM\{0000110B*' | ForEach-Object {
  $id = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName DEVPKEY_Device_HardwareIds).Data |
    Where-Object { $_ -like '*_VID&*' } | Select-Object -First 1
  if ($id) { "$($_.FriendlyName)`t$id" } }"""
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, encoding="utf-8", check=True).stdout
    return [line.split("\t") for line in out.splitlines() if "\t" in line]

if len(sys.argv) > 1:
    hwid = sys.argv[1]
else:
    found = detect()
    if not found:
        sys.exit("no paired A2DP headphones with a VID/PID hardware ID found")
    for n, (name, dev) in enumerate(found, 1):
        print(f"{n}. {name}  {dev}")
    pick = input("number: ") if len(found) > 1 else "1"
    if not pick.isdigit() or not 1 <= int(pick) <= len(found):
        sys.exit("bad number")
    hwid = found[int(pick) - 1][1]
if "0000110b" not in hwid.lower():
    sys.exit("not an A2DP sink hardware ID")
print("using", hwid)
D = pathlib.Path("driver/LdacA2dp")

def edit(name, pattern, repl, count=1):
    p = D / name
    s = p.read_bytes().decode("utf-8").replace("\r\n", "\n")
    s, n = re.subn(pattern, lambda m: repl, s, flags=re.M | re.S)
    if n != count:
        sys.exit(f"{name}: expected {count} match(es), got {n}: {pattern}")
    p.write_bytes(s.replace("\n", "\r\n").encode("utf-8"))

c = "driver.c"
edit(c, r"^ +ACX_DRIVER_CONFIG acxConfig;\n", "")
edit(c, r"^ +ACX_DRIVER_CONFIG_INIT\(&acxConfig\);\n +return AcxDriverInitialize\(driver, &acxConfig\);", "    return STATUS_SUCCESS;")
edit(c, r"^ +ACX_DEVICEINIT_CONFIG acxInitConfig;\n +ACX_DEVICE_CONFIG acxConfig;\n", "")
edit(c, r"^ +/\* The A2DP device is also.*?(?=^ +WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE\(&attributes, DEVICE_CONTEXT\);)", "")
edit(c, r"^ +if \(role == RoleA2dp\) \{\n +ACX_DEVICE_CONFIG_INIT.*?\n +\}\n", "")
edit(c, r"return AcxDeviceAddCircuit\(Device, ctx->Render\);", "return STATUS_SUCCESS;")
edit(c, r"^ +PDEVICE_CONTEXT ctx = GetDeviceContext\(Device\);\n\n +UNREFERENCED_PARAMETER\(Translated\);\n +PAGED_CODE\(\);\n +if \(ctx->Render\)\n +\(VOID\)AcxDeviceRemoveCircuit\(Device, ctx->Render\);\n",
     "    UNREFERENCED_PARAMETER(Device);\n    UNREFERENCED_PARAMETER(Translated);\n    PAGED_CODE();\n")

h = "driver.h"
edit(h, r"^#include <acx\.h>\n", "")
edit(h, r"^ +ACXCIRCUIT Render;\n", "")
edit(h, r"^ +ACXVOLUME VolumeElement;\n +ACXMUTE MuteElement;\n", "")

(D / "audio.c").write_text('''#include "driver.h"

/* No endpoint on Windows 10 yet: the service captures a loopback instead. */
NTSTATUS AudioCreate(_In_ PDEVICE_CONTEXT Ctx)
{
    UNREFERENCED_PARAMETER(Ctx);
    return STATUS_SUCCESS;
}

VOID AudioNameFromBluetooth(_In_ PDEVICE_CONTEXT Ctx)
{
    UNREFERENCED_PARAMETER(Ctx);
}

VOID AudioReadPcm(_In_ PDEVICE_CONTEXT Ctx, _In_ WDFREQUEST Request)
{
    UNREFERENCED_PARAMETER(Ctx);
    WdfRequestComplete(Request, STATUS_NOT_SUPPORTED);
}

VOID AudioFillStatus(_In_ PDEVICE_CONTEXT Ctx, _Inout_ LDACA2DP_STATUS *Out)
{
    UNREFERENCED_PARAMETER(Ctx);
    UNREFERENCED_PARAMETER(Out);
}
''', newline="\r\n")

v = "LdacA2dp.vcxproj"
edit(v, r"^ +<!-- ACX 1\.1[^\n]*\n", "")
edit(v, r"^ +<ACX_VERSION_MAJOR>.*?</ACX_VERSION_MINOR>\n", "")
edit(v, r"\$\(DDK_INC_PATH\)\\acx\\km\\[^;]*;", "")
edit(v, r"^ +<PreprocessorDefinitions>ACX_VERSION[^\n]*\n", "")
edit(v, r"acx\\km\\[^;]*acxstub\.lib;", "")

i = "LdacA2dp.inx"
edit(i, r"10\.0\.\.\.22621", "10.0...19041", 2)
edit(i, r"^; JBL Live.*?(?=^\[LdacA2dp_Device\.NT\]$)", f"%LdacA2dp.DeviceDesc% = LdacA2dp_Device, {hwid}\n\n")
edit(i, r"^; ---- AVRCP: same driver.*?(?=^\[Strings\]$)", "")
print("OK")
