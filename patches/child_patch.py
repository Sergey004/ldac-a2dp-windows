#!/usr/bin/env python3
"""Run after win10_patch.py, in the repo root. Adds the audio child PDO skeleton."""
import sys, pathlib
D = pathlib.Path("driver/LdacA2dp")

def put(name, text):
    (D / name).write_text(text, encoding="utf-8", newline="\r\n")

def edit(name, old, new):
    p = D / name
    s = p.read_bytes().decode("utf-8").replace("\r\n", "\n")
    if s.count(old) != 1:
        sys.exit(f"{name}: expected one match for {old!r}")
    p.write_bytes(s.replace(old, new).replace("\n", "\r\n").encode("utf-8"))

put("audio_if.h", '''/* Contract between LdacA2dp (parent) and the future PortCls child. */
#pragma once

DEFINE_GUID(GUID_LDACA2DP_AUDIO_IF,
    0x8f3a1c52, 0x4b7e, 0x4d19, 0xa6, 0x0b, 0x2e, 0x91, 0x5c, 0x7d, 0x40, 0xaf);

typedef struct _LDACA2DP_AUDIO_IF {
    INTERFACE Header;
    VOID (*SetFormat)(PVOID Ctx, ULONG Rate, USHORT Channels, USHORT Bits);
    VOID (*SetRunning)(PVOID Ctx, BOOLEAN Running);
    VOID (*Write)(PVOID Ctx, const UCHAR *Data, ULONG Length); /* <= DISPATCH_LEVEL */
} LDACA2DP_AUDIO_IF;
''')

put("child.c", r'''#include "driver.h"
#include "audio_if.h"

/* Stubs: the PCM ring from the original audio.c goes here next. */
static VOID IfSetFormat(PVOID Ctx, ULONG Rate, USHORT Channels, USHORT Bits)
{
    UNREFERENCED_PARAMETER(Ctx);
    UNREFERENCED_PARAMETER(Rate);
    UNREFERENCED_PARAMETER(Channels);
    UNREFERENCED_PARAMETER(Bits);
}

static VOID IfSetRunning(PVOID Ctx, BOOLEAN Running)
{
    UNREFERENCED_PARAMETER(Ctx);
    UNREFERENCED_PARAMETER(Running);
}

static VOID IfWrite(PVOID Ctx, const UCHAR *Data, ULONG Length)
{
    UNREFERENCED_PARAMETER(Ctx);
    UNREFERENCED_PARAMETER(Data);
    UNREFERENCED_PARAMETER(Length);
}

NTSTATUS ChildCreate(_In_ PDEVICE_CONTEXT Ctx)
{
    DECLARE_CONST_UNICODE_STRING(id, L"LdacA2dp\\Audio");
    DECLARE_CONST_UNICODE_STRING(instance, L"0");
    DECLARE_CONST_UNICODE_STRING(name, L"LDAC A2DP Audio");
    DECLARE_CONST_UNICODE_STRING(location, L"LdacA2dp");
    PWDFDEVICE_INIT init;
    WDFDEVICE child;
    LDACA2DP_AUDIO_IF itf;
    WDF_QUERY_INTERFACE_CONFIG cfg;
    NTSTATUS status;

    init = WdfPdoInitAllocate(Ctx->Device);
    if (!init)
        return STATUS_INSUFFICIENT_RESOURCES;

    status = WdfPdoInitAssignDeviceID(init, &id);
    if (NT_SUCCESS(status))
        status = WdfPdoInitAddHardwareID(init, &id);
    if (NT_SUCCESS(status))
        status = WdfPdoInitAssignInstanceID(init, &instance);
    if (NT_SUCCESS(status))
        status = WdfPdoInitAddDeviceText(init, &name, &location, 0x409);
    if (NT_SUCCESS(status)) {
        WdfPdoInitSetDefaultLocale(init, 0x409);
        status = WdfDeviceCreate(&init, WDF_NO_OBJECT_ATTRIBUTES, &child);
    }
    if (!NT_SUCCESS(status)) {
        WdfDeviceInitFree(init);
        return status;
    }

    RtlZeroMemory(&itf, sizeof(itf));
    itf.Header.Size = sizeof(itf);
    itf.Header.Version = 1;
    itf.Header.Context = Ctx;
    itf.Header.InterfaceReference = WdfDeviceInterfaceReferenceNoOp;
    itf.Header.InterfaceDereference = WdfDeviceInterfaceDereferenceNoOp;
    itf.SetFormat = IfSetFormat;
    itf.SetRunning = IfSetRunning;
    itf.Write = IfWrite;
    WDF_QUERY_INTERFACE_CONFIG_INIT(&cfg, (PINTERFACE)&itf, &GUID_LDACA2DP_AUDIO_IF, NULL);
    status = WdfDeviceAddQueryInterface(child, &cfg);
    if (NT_SUCCESS(status))
        status = WdfFdoAddStaticChild(Ctx->Device, child);
    if (!NT_SUCCESS(status))
        WdfObjectDelete(child);
    return status;
}
''')

edit("driver.h", "/* audio.c */\n", "/* child.c */\nNTSTATUS ChildCreate(_In_ PDEVICE_CONTEXT Ctx);\n\n/* audio.c */\n")
edit("driver.c", "    PeerAttach(ctx);\n", "    PeerAttach(ctx);\n    status = ChildCreate(ctx);\n    if (!NT_SUCCESS(status))\n        ctx->LastError = status; /* transport still works without audio */\n")
edit("LdacA2dp.vcxproj", '<ClCompile Include="audio.c" />', '<ClCompile Include="audio.c" />\n    <ClCompile Include="child.c" />')
print("OK")
