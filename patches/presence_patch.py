#!/usr/bin/env python3
"""Run in the repo root after volume_driver.py: the audio endpoint exists only while the headphones
are connected (dynamic child list instead of a static child). Idempotent."""
import pathlib, sys
P = pathlib.Path("driver/LdacA2dp")

def rd(n):
    return (P / n).read_bytes().decode("utf-8-sig").replace("\r\n", "\n")

def wr(n, s):
    (P / n).write_bytes(s.replace("\n", "\r\n").encode("utf-8"))

def edit(name, old, new, marker=None):
    s = rd(name)
    if (marker or new) in s:
        return
    if s.count(old) != 1:
        sys.exit(f"{name}: expected one match for {old!r}")
    wr(name, s.replace(old, new))

# ---- driver.h
edit("driver.h", "    WDFWORKITEM VolumeWorkItem;\n",
     "    WDFWORKITEM VolumeWorkItem;\n    WDFTIMER PresenceTimer;  /* is the audio endpoint (child) needed right now? */\n"
     "    BOOLEAN ChildPresent;\n    ULONG AbsentSamples;\n",
     marker="WDFTIMER PresenceTimer;")
edit("driver.h", "NTSTATUS ChildCreate(_In_ PDEVICE_CONTEXT Ctx);\n",
     "typedef struct _LDAC_CHILD_ID {\n    WDF_CHILD_IDENTIFICATION_DESCRIPTION_HEADER Header;\n    ULONG Index;\n} LDAC_CHILD_ID;\n\n"
     "EVT_WDF_CHILD_LIST_CREATE_DEVICE ChildEvtCreateDevice;\n"
     "NTSTATUS ChildStart(_In_ PDEVICE_CONTEXT Ctx);\nVOID ChildStop(_In_ PDEVICE_CONTEXT Ctx);\n",
     marker="ChildEvtCreateDevice;")

# ---- driver.c
edit("driver.c", "    WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE(&attributes, REQUEST_CONTEXT);\n",
     "    if (role == RoleA2dp) {\n        WDF_CHILD_LIST_CONFIG childList;\n\n"
     "        WDF_CHILD_LIST_CONFIG_INIT(&childList, sizeof(LDAC_CHILD_ID), ChildEvtCreateDevice);\n"
     "        WdfFdoInitSetDefaultChildListConfig(DeviceInit, &childList, WDF_NO_OBJECT_ATTRIBUTES);\n    }\n\n"
     "    WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE(&attributes, REQUEST_CONTEXT);\n",
     marker="WdfFdoInitSetDefaultChildListConfig")
edit("driver.c", "    status = ChildCreate(ctx);\n", "    status = ChildStart(ctx);\n", marker="status = ChildStart(ctx);")
edit("driver.c", "    WdfTimerStop(ctx->SignalTimer, TRUE);\n    L2capUnregisterServer(ctx);",
     "    ChildStop(ctx);\n    WdfTimerStop(ctx->SignalTimer, TRUE);\n    L2capUnregisterServer(ctx);", marker="    ChildStop(ctx);\n")

# ---- child.c: replace the static ChildCreate with the dynamic child + presence timer
c = rd("child.c")
if "ChildEvtCreateDevice" not in c:
    i = c.index("NTSTATUS ChildCreate(")
    c = c[:i] + r'''#define LDAC_TRACE(...) DbgPrintEx(DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "LdacA2dp: " __VA_ARGS__)

/* The audio endpoint: a PDO under the A2DP node, created and removed by the child list. */
NTSTATUS ChildEvtCreateDevice(_In_ WDFCHILDLIST ChildList, _In_ PWDF_CHILD_IDENTIFICATION_DESCRIPTION_HEADER Identification,
                              _Inout_ PWDFDEVICE_INIT ChildInit)
{
    DECLARE_CONST_UNICODE_STRING(id, L"LdacA2dp\\Audio");
    DECLARE_CONST_UNICODE_STRING(instance, L"0");
    DECLARE_CONST_UNICODE_STRING(location, L"LdacA2dp");
    PDEVICE_CONTEXT Ctx = GetDeviceContext(WdfChildListGetDevice(ChildList));
    WCHAR nameBuffer[BTH_MAX_NAME_SIZE];
    UNICODE_STRING name;
    PWDFDEVICE_INIT init = ChildInit;
    WDFDEVICE child = NULL;
    LDACA2DP_AUDIO_IF itf;
    WDF_QUERY_INTERFACE_CONFIG cfg;
    NTSTATUS status;

    UNREFERENCED_PARAMETER(Identification);
    ChildName(Ctx, nameBuffer, RTL_NUMBER_OF(nameBuffer));
    RtlInitUnicodeString(&name, nameBuffer);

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
        if (init)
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
    itf.SetVolume = IfSetVolume;
    itf.GetVolume = IfGetVolume;
    WDF_QUERY_INTERFACE_CONFIG_INIT(&cfg, (PINTERFACE)&itf, &GUID_LDACA2DP_AUDIO_IF, NULL);
    return WdfDeviceAddQueryInterface(child, &cfg);
}

static VOID ChildSetPresent(_In_ PDEVICE_CONTEXT Ctx, _In_ BOOLEAN Present)
{
    LDAC_CHILD_ID id;
    WDFCHILDLIST list = WdfFdoGetDefaultChildList(Ctx->Device);

    WDF_CHILD_IDENTIFICATION_DESCRIPTION_HEADER_INIT(&id.Header, sizeof(id));
    id.Index = 0;
    if (Present)
        (VOID)WdfChildListAddOrUpdateChildDescriptionAsPresent(list, &id.Header, NULL);
    else
        (VOID)WdfChildListUpdateChildDescriptionAsMissing(list, &id.Header);
    Ctx->ChildPresent = Present;
    LDAC_TRACE("headphones %s: audio endpoint %s\n", Present ? "connected" : "gone", Present ? "added" : "removed");
}

/* On the air: the A2DP signaling channel is open, or Windows says the device is connected. */
static BOOLEAN HeadphonesConnected(_In_ PDEVICE_CONTEXT Ctx)
{
    BTH_DEVICE_INFO info;
    WDF_MEMORY_DESCRIPTOR out;
    WDF_REQUEST_SEND_OPTIONS options;
    BOOLEAN open;

    WdfSpinLockAcquire(Ctx->Lock);
    open = Ctx->Sig.Open ? TRUE : FALSE;
    WdfSpinLockRelease(Ctx->Lock);
    if (open)
        return TRUE;
    RtlZeroMemory(&info, sizeof(info));
    WDF_MEMORY_DESCRIPTOR_INIT_BUFFER(&out, &info, sizeof(info));
    WDF_REQUEST_SEND_OPTIONS_INIT(&options, WDF_REQUEST_SEND_OPTION_TIMEOUT);
    WDF_REQUEST_SEND_OPTIONS_SET_TIMEOUT(&options, WDF_REL_TIMEOUT_IN_SEC(2));
    if (!NT_SUCCESS(WdfIoTargetSendInternalIoctlSynchronously(Ctx->IoTarget, NULL, IOCTL_INTERNAL_BTHENUM_GET_DEVINFO, NULL,
                                                              &out, &options, NULL)))
        return FALSE;
    return (info.flags & BDIF_CONNECTED) != 0;
}

static VOID ChildEvtPresenceTimer(_In_ WDFTIMER Timer)
{
    PDEVICE_CONTEXT ctx = GetDeviceContext(WdfTimerGetParentObject(Timer));

    if (HeadphonesConnected(ctx)) {
        ctx->AbsentSamples = 0;
        if (!ctx->ChildPresent)
            ChildSetPresent(ctx, TRUE);
    } else if (ctx->ChildPresent && ++ctx->AbsentSamples >= 4) { /* a reconnect of the session must not blink the endpoint */
        ctx->AbsentSamples = 0;
        ChildSetPresent(ctx, FALSE);
    }
}

NTSTATUS ChildStart(_In_ PDEVICE_CONTEXT Ctx)
{
    WDF_TIMER_CONFIG config;
    WDF_OBJECT_ATTRIBUTES attributes;
    NTSTATUS status;

    WDF_TIMER_CONFIG_INIT_PERIODIC(&config, ChildEvtPresenceTimer, 1000);
    config.AutomaticSerialization = FALSE;
    WDF_OBJECT_ATTRIBUTES_INIT(&attributes);
    attributes.ParentObject = Ctx->Device;
    attributes.ExecutionLevel = WdfExecutionLevelPassive; /* the GET_DEVINFO request waits */
    status = WdfTimerCreate(&config, &attributes, &Ctx->PresenceTimer);
    if (!NT_SUCCESS(status))
        return status;
    if (HeadphonesConnected(Ctx))
        ChildSetPresent(Ctx, TRUE);
    WdfTimerStart(Ctx->PresenceTimer, WDF_REL_TIMEOUT_IN_MS(1000));
    return STATUS_SUCCESS;
}

VOID ChildStop(_In_ PDEVICE_CONTEXT Ctx)
{
    if (Ctx->PresenceTimer)
        WdfTimerStop(Ctx->PresenceTimer, TRUE);
}
'''
    wr("child.c", c)
print("OK")