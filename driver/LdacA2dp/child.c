#include "driver.h"
#include "audio_if.h"

/* The headphones' Bluetooth name; `name` keeps its default if there is none. */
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

NTSTATUS ChildCreate(_In_ PDEVICE_CONTEXT Ctx)
{
    DECLARE_CONST_UNICODE_STRING(id, L"LdacA2dp\\Audio");
    DECLARE_CONST_UNICODE_STRING(instance, L"0");
    WCHAR nameBuffer[BTH_MAX_NAME_SIZE];
    UNICODE_STRING name;
    DECLARE_CONST_UNICODE_STRING(location, L"LdacA2dp");
    PWDFDEVICE_INIT init;
    WDFDEVICE child = NULL;
    LDACA2DP_AUDIO_IF itf;
    WDF_QUERY_INTERFACE_CONFIG cfg;
    NTSTATUS status;

    ChildName(Ctx, nameBuffer, RTL_NUMBER_OF(nameBuffer));
    RtlInitUnicodeString(&name, nameBuffer);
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
    itf.SetVolume = IfSetVolume;
    itf.GetVolume = IfGetVolume;
    WDF_QUERY_INTERFACE_CONFIG_INIT(&cfg, (PINTERFACE)&itf, &GUID_LDACA2DP_AUDIO_IF, NULL);
    status = WdfDeviceAddQueryInterface(child, &cfg);
    if (NT_SUCCESS(status))
        status = WdfFdoAddStaticChild(Ctx->Device, child);
    if (!NT_SUCCESS(status))
        WdfObjectDelete(child);
    return status;
}
