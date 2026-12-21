#!/usr/bin/env python3
"""Run after win10_patch.py and child_patch.py, in the repo root:
restores the PCM ring, wires it to the child interface, names the child after the headphones."""
import pathlib, re, subprocess, sys
D = pathlib.Path("driver/LdacA2dp")

def read(n):
    return (D / n).read_bytes().decode("utf-8").replace("\r\n", "\n")

def write(n, s):
    (D / n).write_bytes(s.replace("\n", "\r\n").encode("utf-8"))

def cut(s, a, b):
    i, j = s.find(a), s.find(b)
    if i < 0 or j < i:
        sys.exit(f"marker not found: {a!r} .. {b!r}")
    return s[i:j]

orig = subprocess.run(["git", "show", "HEAD:driver/LdacA2dp/audio.c"], capture_output=True,
                      check=True).stdout.decode("utf-8").replace("\r\n", "\n")
ring = cut(orig, "/* Fill one waiting READ_PCM", "/* ---- volume:")

write("audio.c", '''#include "driver.h"
#include "audio_if.h"

''' + ring + r'''NTSTATUS AudioCreate(_In_ PDEVICE_CONTEXT Ctx)
{
    WDF_OBJECT_ATTRIBUTES attributes;
    WDF_IO_QUEUE_CONFIG queueConfig;
    WDFMEMORY ringMemory;
    NTSTATUS status;

    WDF_OBJECT_ATTRIBUTES_INIT(&attributes);
    attributes.ParentObject = Ctx->Device;
    status = WdfMemoryCreate(&attributes, NonPagedPoolNx, LDACA2DP_POOL_TAG, LDACA2DP_PCM_RING_SIZE, &ringMemory,
                             (PVOID *)&Ctx->PcmRing);
    if (!NT_SUCCESS(status))
        return status;
    Ctx->PcmRingSize = LDACA2DP_PCM_RING_SIZE;
    status = WdfSpinLockCreate(&attributes, &Ctx->PcmLock);
    if (!NT_SUCCESS(status))
        return status;
    WDF_IO_QUEUE_CONFIG_INIT(&queueConfig, WdfIoQueueDispatchManual);
    queueConfig.PowerManaged = WdfFalse;
    return WdfIoQueueCreate(Ctx->Device, &queueConfig, WDF_NO_OBJECT_ATTRIBUTES, &Ctx->PcmReadQueue);
}

VOID AudioNameFromBluetooth(_In_ PDEVICE_CONTEXT Ctx)
{
    UNREFERENCED_PARAMETER(Ctx); /* the child is named in child.c */
}

VOID IfSetFormat(PVOID Context, ULONG Rate, USHORT Channels, USHORT Bits)
{
    PDEVICE_CONTEXT ctx = (PDEVICE_CONTEXT)Context;

    WdfSpinLockAcquire(ctx->PcmLock);
    RtlZeroMemory(&ctx->PcmFormat, sizeof(ctx->PcmFormat));
    ctx->PcmFormat.SampleRate = Rate;
    ctx->PcmFormat.Channels = Channels;
    ctx->PcmFormat.BitsPerSample = Bits;
    ctx->PcmFormat.ValidBits = Bits;
    ctx->PcmFormat.Flags = LDACA2DP_PCM_DISCONTINUITY;
    ctx->PcmBlockAlign = Channels * (Bits / 8u);
    ctx->PcmReadPos = 0;
    ctx->PcmCount = 0;
    ctx->PcmOpenStreams = 1;
    WdfSpinLockRelease(ctx->PcmLock);
}

VOID IfSetRunning(PVOID Context, BOOLEAN Running)
{
    PDEVICE_CONTEXT ctx = (PDEVICE_CONTEXT)Context;

    WdfSpinLockAcquire(ctx->PcmLock);
    ctx->PcmRunning = Running;
    WdfSpinLockRelease(ctx->PcmLock);
}

VOID IfWrite(PVOID Context, const UCHAR *Data, ULONG Length)
{
    PcmWrite((PDEVICE_CONTEXT)Context, Data, Length);
}
''')

write("audio_if.h", read("audio_if.h") + '''
VOID IfSetFormat(PVOID Context, ULONG Rate, USHORT Channels, USHORT Bits);
VOID IfSetRunning(PVOID Context, BOOLEAN Running);
VOID IfWrite(PVOID Context, const UCHAR *Data, ULONG Length);
''')

c = read("child.c")
c = c.replace(cut(c, "/* Stubs:", "NTSTATUS ChildCreate"), r'''/* The headphones' Bluetooth name; `name` keeps its default if there is none. */
static VOID ChildName(_In_ PDEVICE_CONTEXT Ctx, _Out_writes_(Chars) PWCHAR Name, _In_ ULONG Chars)
{
    BTH_DEVICE_INFO info;
    WDF_MEMORY_DESCRIPTOR out;
    ULONG bytes = 0;

    (VOID)RtlStringCchCopyW(Name, Chars, L"LDAC A2DP Audio");
    RtlZeroMemory(&info, sizeof(info));
    WDF_MEMORY_DESCRIPTOR_INIT_BUFFER(&out, &info, sizeof(info));
    if (!NT_SUCCESS(WdfIoTargetSendInternalIoctlSynchronously(Ctx->IoTarget, NULL, IOCTL_INTERNAL_BTHENUM_GET_DEVINFO,
                                                              NULL, &out, NULL, NULL)) ||
        !(info.flags & BDIF_NAME) || !info.name[0])
        return;
    info.name[BTH_MAX_NAME_SIZE - 1] = 0;
    if (NT_SUCCESS(RtlUTF8ToUnicodeN(Name, (Chars - 1) * sizeof(WCHAR), &bytes, info.name,
                                     (ULONG)strnlen(info.name, BTH_MAX_NAME_SIZE))))
        Name[bytes / sizeof(WCHAR)] = 0;
}

''')
c, n = re.subn(r'    DECLARE_CONST_UNICODE_STRING\(name, L"LDAC A2DP Audio"\);\n',
               '    WCHAR nameBuffer[BTH_MAX_NAME_SIZE];\n    UNICODE_STRING name;\n', c)
if n != 1:
    sys.exit("child.c: name declaration not found")
c = c.replace("    init = WdfPdoInitAllocate(Ctx->Device);\n",
              "    ChildName(Ctx, nameBuffer, RTL_NUMBER_OF(nameBuffer));\n    RtlInitUnicodeString(&name, nameBuffer);\n"
              "    init = WdfPdoInitAllocate(Ctx->Device);\n")
write("child.c", c)
print("OK")