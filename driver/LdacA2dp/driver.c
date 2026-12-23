#include "driver.h"

#ifdef ALLOC_PRAGMA
#pragma alloc_text(INIT, DriverEntry)
#pragma alloc_text(PAGE, LdacA2dpEvtDeviceAdd)
#pragma alloc_text(PAGE, LdacA2dpEvtPrepareHardware)
#pragma alloc_text(PAGE, LdacA2dpEvtReleaseHardware)
#endif

NTSTATUS DriverEntry(_In_ PDRIVER_OBJECT DriverObject, _In_ PUNICODE_STRING RegistryPath)
{
    WDF_DRIVER_CONFIG config;
    WDFDRIVER driver;
    NTSTATUS status;

    WDF_DRIVER_CONFIG_INIT(&config, LdacA2dpEvtDeviceAdd);
    config.DriverPoolTag = LDACA2DP_POOL_TAG;
    status = WdfDriverCreate(DriverObject, RegistryPath, WDF_NO_OBJECT_ATTRIBUTES, &config, &driver);
    if (!NT_SUCCESS(status))
        return status;
    PeerInitialize();
    return STATUS_SUCCESS;
}

/* Which of the headphones' devnodes this is, from its hardware IDs. */
static DEVICE_ROLE DetectRole(_In_ PWDFDEVICE_INIT DeviceInit)
{
    WCHAR ids[512];
    ULONG got = 0;
    PWCHAR p;

    RtlZeroMemory(ids, sizeof(ids));
    if (!NT_SUCCESS(WdfFdoInitQueryProperty(DeviceInit, DevicePropertyHardwareID, sizeof(ids) - 2 * sizeof(WCHAR), ids,
                                            &got)))
        return RoleA2dp;
    for (p = ids; *p; p++) {
        if (_wcsnicmp(p, L"{0000110e", 9) == 0)
            return RoleAvrcp;
        if (_wcsnicmp(p, L"{0000110c", 9) == 0)
            return RoleIdle;
    }
    return RoleA2dp;
}

NTSTATUS LdacA2dpEvtDeviceAdd(_In_ WDFDRIVER Driver, _Inout_ PWDFDEVICE_INIT DeviceInit)
{
    WDF_PNPPOWER_EVENT_CALLBACKS pnp;
    WDF_OBJECT_ATTRIBUTES attributes;
    WDF_IO_QUEUE_CONFIG queueConfig;
    WDF_TIMER_CONFIG timerConfig;
    WDF_DEVICE_PNP_CAPABILITIES pnpCaps;
    WDFDEVICE device;
    PDEVICE_CONTEXT ctx;
    DEVICE_ROLE role;
    NTSTATUS status;

    UNREFERENCED_PARAMETER(Driver);
    PAGED_CODE();

    role = DetectRole(DeviceInit);
    if (role == RoleIdle) {
        WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE(&attributes, DEVICE_CONTEXT);
        status = WdfDeviceCreate(&DeviceInit, &attributes, &device);
        if (NT_SUCCESS(status))
            GetDeviceContext(device)->Role = RoleIdle;
        return status;
    }

    WDF_PNPPOWER_EVENT_CALLBACKS_INIT(&pnp);
    pnp.EvtDevicePrepareHardware = LdacA2dpEvtPrepareHardware;
    pnp.EvtDeviceReleaseHardware = LdacA2dpEvtReleaseHardware;
    pnp.EvtDeviceSelfManagedIoInit = LdacA2dpEvtSelfManagedIoInit;
    pnp.EvtDeviceSelfManagedIoCleanup = LdacA2dpEvtSelfManagedIoCleanup;
    WdfDeviceInitSetPnpPowerEventCallbacks(DeviceInit, &pnp);

    if (role == RoleA2dp) {
        WDF_CHILD_LIST_CONFIG childList;

        WDF_CHILD_LIST_CONFIG_INIT(&childList, sizeof(LDAC_CHILD_ID), ChildEvtCreateDevice);
        WdfFdoInitSetDefaultChildListConfig(DeviceInit, &childList, WDF_NO_OBJECT_ATTRIBUTES);
    }

    WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE(&attributes, REQUEST_CONTEXT);
    WdfDeviceInitSetRequestAttributes(DeviceInit, &attributes);

    WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE(&attributes, DEVICE_CONTEXT);
    status = WdfDeviceCreate(&DeviceInit, &attributes, &device);
    if (!NT_SUCCESS(status))
        return status;
    WDF_DEVICE_PNP_CAPABILITIES_INIT(&pnpCaps);
    pnpCaps.SurpriseRemovalOK = WdfTrue;
    WdfDeviceSetPnpCapabilities(device, &pnpCaps);

    ctx = GetDeviceContext(device);
    ctx->Device = device;
    ctx->Role = role;
    ctx->Psm = role == RoleAvrcp ? AVRCP_PSM : AVDTP_PSM;
    ctx->RemoteVolume = -1;
    ctx->HeadphoneVolume = -1;
    ctx->IoTarget = WdfDeviceGetIoTarget(device);
    ctx->Sig.Device = ctx;
    ctx->Sig.Kind = ChannelSignaling;
    ctx->Media.Device = ctx;
    ctx->Media.Kind = ChannelMedia;
    a2dp_prefs_default(&ctx->Prefs);

    WDF_OBJECT_ATTRIBUTES_INIT(&attributes);
    attributes.ParentObject = device;
    status = WdfSpinLockCreate(&attributes, &ctx->Lock);
    if (!NT_SUCCESS(status))
        return status;

    WDF_TIMER_CONFIG_INIT(&timerConfig, LdacA2dpEvtSignalTimer);
    WDF_OBJECT_ATTRIBUTES_INIT(&attributes);
    attributes.ParentObject = device;
    status = WdfTimerCreate(&timerConfig, &attributes, &ctx->SignalTimer);
    if (!NT_SUCCESS(status))
        return status;
    if (role == RoleAvrcp)
        return STATUS_SUCCESS; /* no I/O interface: AVRCP talks only to the headphones and VHF */

    WDF_IO_QUEUE_CONFIG_INIT_DEFAULT_QUEUE(&queueConfig, WdfIoQueueDispatchParallel);
    queueConfig.EvtIoDeviceControl = LdacA2dpEvtIoDeviceControl;
    status = WdfIoQueueCreate(device, &queueConfig, WDF_NO_OBJECT_ATTRIBUTES, WDF_NO_HANDLE);
    if (!NT_SUCCESS(status))
        return status;

    status = AudioCreate(ctx);
    if (!NT_SUCCESS(status))
        return status;

    return WdfDeviceCreateDeviceInterface(device, &GUID_DEVINTERFACE_LDACA2DP, NULL);
}

NTSTATUS LdacA2dpEvtPrepareHardware(_In_ WDFDEVICE Device, _In_ WDFCMRESLIST Raw, _In_ WDFCMRESLIST Translated)
{
    PDEVICE_CONTEXT ctx = GetDeviceContext(Device);
    NTSTATUS status;

    UNREFERENCED_PARAMETER(Raw);
    UNREFERENCED_PARAMETER(Translated);
    PAGED_CODE();
    if (ctx->Role == RoleIdle)
        return STATUS_SUCCESS;

    status = WdfFdoQueryForInterface(Device, &GUID_BTHDDI_PROFILE_DRIVER_INTERFACE,
                                     (PINTERFACE)&ctx->ProfileInterface, sizeof(ctx->ProfileInterface),
                                     BTHDDI_PROFILE_DRIVER_INTERFACE_VERSION_FOR_QI, NULL);
    if (!NT_SUCCESS(status))
        return status;

    status = L2capInitialize(ctx);
    if (!NT_SUCCESS(status) || ctx->Role != RoleA2dp)
        return status;
    AudioNameFromBluetooth(ctx); /* before the endpoint gets built */
    return STATUS_SUCCESS;
}

NTSTATUS LdacA2dpEvtReleaseHardware(_In_ WDFDEVICE Device, _In_ WDFCMRESLIST Translated)
{
    UNREFERENCED_PARAMETER(Device);
    UNREFERENCED_PARAMETER(Translated);
    PAGED_CODE();
    return STATUS_SUCCESS;
}

NTSTATUS LdacA2dpEvtSelfManagedIoInit(_In_ WDFDEVICE Device)
{
    PDEVICE_CONTEXT ctx = GetDeviceContext(Device);
    NTSTATUS status;

    if (ctx->Role == RoleIdle)
        return STATUS_SUCCESS;
    status = L2capQueryAddresses(ctx);
    if (!NT_SUCCESS(status))
        return status;
    if (ctx->Role == RoleAvrcp)
        return AvrcpStart(ctx);

    WdfSpinLockAcquire(ctx->Lock);
    avdtp_src_init(&ctx->Avdtp, &LdacA2dpAvdtpOps, ctx, &ctx->Prefs);
    ctx->Avdtp.auto_start = 0; /* START follows the audio, driven by the service */
    WdfSpinLockRelease(ctx->Lock);

    /* Accept AVDTP channels the sink opens itself (typical after it reconnects). */
    status = L2capRegisterServer(ctx);
    if (!NT_SUCCESS(status))
        return status;

    /* Like the captured reference session, configure the stream right away with
     * default preferences; the service may reconnect with its own via
     * IOCTL_LDACA2DP_CONNECT. The open is asynchronous, so a sink that is off or
     * out of range does not hold up device start; the failure lands in LastError. */
    status = L2capOpenChannel(&ctx->Sig);
    if (!NT_SUCCESS(status)) {
        WdfSpinLockAcquire(ctx->Lock);
        ctx->LastError = status;
        WdfSpinLockRelease(ctx->Lock);
    }
    PeerAttach(ctx);
    status = ChildStart(ctx);
    if (!NT_SUCCESS(status))
        ctx->LastError = status; /* transport still works without audio */
    return STATUS_SUCCESS;
}

VOID LdacA2dpEvtSelfManagedIoCleanup(_In_ WDFDEVICE Device)
{
    PDEVICE_CONTEXT ctx = GetDeviceContext(Device);

    if (ctx->Role == RoleIdle)
        return;
    if (ctx->Role == RoleAvrcp)
        AvrcpStop(ctx);
    else
        PeerDetach(ctx);
    ChildStop(ctx);
    WdfTimerStop(ctx->SignalTimer, TRUE);
    L2capUnregisterServer(ctx); /* no new incoming channels from here on */
    L2capCloseChannelSync(&ctx->Media);
    L2capCloseChannelSync(&ctx->Sig); /* completes the pending signaling read */
}

VOID LdacA2dpEvtSignalTimer(_In_ WDFTIMER Timer)
{
    PDEVICE_CONTEXT ctx = GetDeviceContext(WdfTimerGetParentObject(Timer));

    if (ctx->Role == RoleAvrcp) {
        AvrcpOnTimer(ctx);
        return;
    }
    WdfSpinLockAcquire(ctx->Lock);
    if (ctx->Avdtp.state == AVDTP_SRC_WAIT_MEDIA && !ctx->Avdtp.pend_active) {
        ctx->LastError = STATUS_IO_TIMEOUT; /* media channel never came up */
        (VOID)avdtp_src_abort(&ctx->Avdtp);
    } else {
        avdtp_src_timeout(&ctx->Avdtp);
    }
    WdfSpinLockRelease(ctx->Lock);
    AvdtpRunDeferred(ctx);
}
