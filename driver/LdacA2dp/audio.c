#include "driver.h"
#include "audio_if.h"

/* Fill one waiting READ_PCM from the ring. Called with PcmLock held. */
static NTSTATUS PcmFill(_In_ PDEVICE_CONTEXT Ctx, _In_ WDFREQUEST Request, _Out_ size_t *Info)
{
    LDACA2DP_PCM_HEADER *hdr;
    size_t outLen;
    ULONG n, first, block = Ctx->PcmBlockAlign ? Ctx->PcmBlockAlign : 1;
    NTSTATUS status = WdfRequestRetrieveOutputBuffer(Request, sizeof(*hdr) + block, (PVOID *)&hdr, &outLen);

    *Info = 0;
    if (!NT_SUCCESS(status))
        return status;
    n = (ULONG)min((size_t)Ctx->PcmCount, outLen - sizeof(*hdr));
    n -= n % block;
    *hdr = Ctx->PcmFormat;
    hdr->Bytes = n;
    Ctx->PcmFormat.Flags &= ~LDACA2DP_PCM_DISCONTINUITY;

    first = min(n, Ctx->PcmRingSize - Ctx->PcmReadPos);
    RtlCopyMemory(hdr + 1, Ctx->PcmRing + Ctx->PcmReadPos, first);
    RtlCopyMemory((PUCHAR)(hdr + 1) + first, Ctx->PcmRing, n - first);
    Ctx->PcmReadPos = (Ctx->PcmReadPos + n) % Ctx->PcmRingSize;
    Ctx->PcmCount -= n;
    *Info = sizeof(*hdr) + n;
    return STATUS_SUCCESS;
}

/* Hand waiting READ_PCM requests whatever the ring holds. */
static VOID PcmDeliver(_In_ PDEVICE_CONTEXT Ctx)
{
    for (;;) {
        WDFREQUEST request;
        NTSTATUS status;
        size_t info;

        WdfSpinLockAcquire(Ctx->PcmLock);
        if (Ctx->PcmCount < Ctx->PcmBlockAlign || !NT_SUCCESS(WdfIoQueueRetrieveNextRequest(Ctx->PcmReadQueue, &request))) {
            WdfSpinLockRelease(Ctx->PcmLock);
            return;
        }
        status = PcmFill(Ctx, request, &info);
        WdfSpinLockRelease(Ctx->PcmLock);
        WdfRequestCompleteWithInformation(request, status, info);
    }
}

static VOID PcmWrite(_In_ PDEVICE_CONTEXT Ctx, _In_reads_bytes_(Length) const UCHAR *Data, _In_ ULONG Length)
{
    ULONG size = Ctx->PcmRingSize, writePos, first;

    if (Length > size) {
        Data += Length - size;
        Length = size;
    }
    WdfSpinLockAcquire(Ctx->PcmLock);
    if (Ctx->PcmCount + Length > size) { /* nobody reads: drop the oldest */
        ULONG drop = Ctx->PcmCount + Length - size;
        ULONG block = Ctx->PcmBlockAlign ? Ctx->PcmBlockAlign : 1;
        drop += (block - drop % block) % block;
        drop = min(drop, Ctx->PcmCount);
        Ctx->PcmReadPos = (Ctx->PcmReadPos + drop) % size;
        Ctx->PcmCount -= drop;
        Ctx->PcmDroppedBytes += drop;
        Ctx->PcmFormat.Flags |= LDACA2DP_PCM_DISCONTINUITY;
    }
    writePos = (Ctx->PcmReadPos + Ctx->PcmCount) % size;
    first = min(Length, size - writePos);
    RtlCopyMemory(Ctx->PcmRing + writePos, Data, first);
    RtlCopyMemory(Ctx->PcmRing, Data + first, Length - first);
    Ctx->PcmCount += Length;
    WdfSpinLockRelease(Ctx->PcmLock);
    PcmDeliver(Ctx);
}

VOID AudioReadPcm(_In_ PDEVICE_CONTEXT Ctx, _In_ WDFREQUEST Request)
{
    NTSTATUS status;
    size_t info = 0;

    WdfSpinLockAcquire(Ctx->PcmLock);
    if (Ctx->PcmCount >= Ctx->PcmBlockAlign && Ctx->PcmBlockAlign) {
        status = PcmFill(Ctx, Request, &info);
        WdfSpinLockRelease(Ctx->PcmLock);
        WdfRequestCompleteWithInformation(Request, status, info);
        return;
    }
    WdfSpinLockRelease(Ctx->PcmLock);
    /* Nothing yet: wait in the manual queue (cancellable there). Audio written
     * in between is picked up by the next packet's PcmDeliver, 10 ms later. */
    status = WdfRequestForwardToIoQueue(Request, Ctx->PcmReadQueue);
    if (!NT_SUCCESS(status))
        WdfRequestComplete(Request, status);
}

VOID AudioFillStatus(_In_ PDEVICE_CONTEXT Ctx, _Inout_ LDACA2DP_STATUS *Out)
{
    WdfSpinLockAcquire(Ctx->PcmLock);
    Out->PcmSampleRate = Ctx->PcmFormat.SampleRate;
    Out->PcmChannels = Ctx->PcmFormat.Channels;
    Out->PcmBitsPerSample = Ctx->PcmFormat.BitsPerSample;
    Out->PcmRunning = Ctx->PcmRunning;
    Out->PcmOpen = Ctx->PcmOpenStreams > 0;
    Out->PcmBuffered = Ctx->PcmCount;
    Out->PcmDroppedBytes = Ctx->PcmDroppedBytes;
    WdfSpinLockRelease(Ctx->PcmLock);
    Out->VolumeLevel = Ctx->VolumeLevel;
    Out->Muted = Ctx->Muted != 0;
    Out->AbsoluteVolume = PeerAbsoluteVolume(Ctx);
    Out->Reserved3 = (UINT8)Ctx->VolumeSeq; /* changes when the headphones report a volume */
    {
        LONG err;
        Out->AvrcpState = PeerAvrcpState(Ctx, &err);
        Out->AvrcpLastError = err;
    }
}

/* ---- volume: Windows' endpoint volume <-> AVRCP absolute volume ----------------- */

/* The volume element spans -63.5..0 dB in 0.5 dB steps. With a hardware
 * volume element the audio engine no longer scales the PCM; the headphones do
 * (AVRCP absolute volume), or the service when they have none.
 *
 * Windows maps its slider onto that range with an audio taper (roughly
 * 34 dB per decade); AVRCP volume is linear in the slider position, as the
 * inbox stack and phones do it. Measured on the stand with
 * IAudioEndpointVolume::SetMasterVolumeLevelScalar (tools/stand/set-volume.ps1):
 * slider percent -> dB x10. */
static const struct { SHORT Percent, Db10; } g_Taper[] = {
    { 0, -635 }, { 1, -560 }, { 2, -509 }, { 5, -416 }, { 10, -330 }, { 15, -276 }, { 20, -236 }, { 25, -204 },
    { 30, -178 }, { 35, -155 }, { 40, -136 }, { 45, -119 }, { 50, -103 }, { 55, -89 }, { 60, -76 }, { 65, -64 },
    { 70, -53 }, { 75, -43 }, { 80, -33 }, { 85, -24 }, { 90, -16 }, { 95, -8 }, { 100, 0 },
};

/* slider position in 1/1000 percent for a level in 1/65536 dB */
static LONG TaperLevelToMilliPercent(_In_ LONG Level)
{
    LONG db1000 = (LONG)(((LONGLONG)Level * 1000) / 65536); /* dB x1000 */
    ULONG i;

    if (db1000 <= g_Taper[0].Db10 * 100)
        return 0;
    for (i = 1; i < RTL_NUMBER_OF(g_Taper); i++) {
        LONG d0 = g_Taper[i - 1].Db10 * 100, d1 = g_Taper[i].Db10 * 100;
        if (db1000 <= d1) {
            LONG p0 = g_Taper[i - 1].Percent * 1000, p1 = g_Taper[i].Percent * 1000;
            return p0 + (LONG)((LONGLONG)(db1000 - d0) * (p1 - p0) / (d1 - d0));
        }
    }
    return 100000;
}

/* level in 1/65536 dB for a slider position in 1/1000 percent */
static LONG TaperMilliPercentToLevel(_In_ LONG MilliPercent)
{
    ULONG i;

    if (MilliPercent <= 0)
        return LDACA2DP_VOLUME_MIN;
    for (i = 1; i < RTL_NUMBER_OF(g_Taper); i++) {
        LONG p0 = g_Taper[i - 1].Percent * 1000, p1 = g_Taper[i].Percent * 1000;
        if (MilliPercent <= p1) {
            LONG d0 = g_Taper[i - 1].Db10 * 100, d1 = g_Taper[i].Db10 * 100;
            LONG db1000 = d0 + (LONG)((LONGLONG)(MilliPercent - p0) * (d1 - d0) / (p1 - p0));
            return (LONG)((LONGLONG)db1000 * 65536 / 1000);
        }
    }
    return 0;
}

UCHAR AudioLevelToAvrcp(_In_ LONG Level, _In_ ULONG Muted)
{
    LONG v;

    if (Muted)
        return 0;
    v = (TaperLevelToMilliPercent(Level) * AVRCP_VOLUME_MAX + 50000) / 100000;
    return (UCHAR)(v < 0 ? 0 : v > AVRCP_VOLUME_MAX ? AVRCP_VOLUME_MAX : v);
}

LONG AudioAvrcpToLevel(_In_ UCHAR Volume)
{
    LONG level = TaperMilliPercentToLevel(((LONG)(Volume & AVRCP_VOLUME_MAX) * 100000 + AVRCP_VOLUME_MAX / 2) /
                                          AVRCP_VOLUME_MAX);

    return level > 0 ? 0 : level; /* not snapped to 0.5 dB: near 0 dB a step is ~3 % of the slider */
}


/* The headphones changed their volume (AVRCP): remember it; the service moves Windows' slider. */
VOID AudioEvtVolumeWorkItem(_In_ WDFWORKITEM WorkItem)
{
    PDEVICE_CONTEXT ctx = GetDeviceContext(WdfWorkItemGetParentObject(WorkItem));
    LONG v = InterlockedExchange(&ctx->RemoteVolume, -1);

    if (v < 0)
        return;
    InterlockedExchange(&ctx->LastAvrcpVolume, v);
    ctx->VolumeLevel = AudioAvrcpToLevel((UCHAR)v);
    InterlockedExchange64(&ctx->VolumeQuietUntil, (LONGLONG)KeQueryInterruptTime() + 3 * 10000000LL);
    InterlockedIncrement(&ctx->VolumeSeq);
}

/* Windows moved the endpoint volume: tell the headphones, unless they are already there. */
VOID IfSetVolume(PVOID Context, LONG Level, ULONG Muted)
{
    PDEVICE_CONTEXT ctx = (PDEVICE_CONTEXT)Context;
    LONG avrcp, last;

    if ((LONGLONG)KeQueryInterruptTime() < ctx->VolumeQuietUntil) {
        DbgPrintEx(DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "LdacA2dp: volume FROM Windows ignored (level %ld): connecting or the headphones just reported\n", Level);
        return;
    }
    Level = Level < LDACA2DP_VOLUME_MIN ? LDACA2DP_VOLUME_MIN : Level > 0 ? 0 : Level;
    ctx->VolumeLevel = Level;
    ctx->Muted = Muted != 0;
    avrcp = AudioLevelToAvrcp(Level, ctx->Muted);
    last = ctx->LastAvrcpVolume;
    if (last >= 0 && avrcp >= last - 1 && avrcp <= last + 1 && (avrcp != 0) == (last != 0))
        return; /* an echo of what the headphones reported (Windows rounds the level) */
    InterlockedExchange(&ctx->LastAvrcpVolume, avrcp);
    PeerSendVolume(ctx, (UCHAR)avrcp);
}

VOID IfGetVolume(PVOID Context, LONG *Level, ULONG *Muted)
{
    PDEVICE_CONTEXT ctx = (PDEVICE_CONTEXT)Context;

    *Level = ctx->VolumeLevel;
    *Muted = ctx->Muted;
}

NTSTATUS AudioCreate(_In_ PDEVICE_CONTEXT Ctx)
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
    status = WdfIoQueueCreate(Ctx->Device, &queueConfig, WDF_NO_OBJECT_ATTRIBUTES, &Ctx->PcmReadQueue);
    if (!NT_SUCCESS(status))
        return status;
    {
        WDF_WORKITEM_CONFIG workConfig;

        WDF_WORKITEM_CONFIG_INIT(&workConfig, AudioEvtVolumeWorkItem);
        WDF_OBJECT_ATTRIBUTES_INIT(&attributes);
        attributes.ParentObject = Ctx->Device;
        status = WdfWorkItemCreate(&workConfig, &attributes, &Ctx->VolumeWorkItem);
        if (!NT_SUCCESS(status))
            return status;
    }
    Ctx->RemoteVolume = -1;
    Ctx->LastAvrcpVolume = -1;
    Ctx->VolumeLevel = AudioAvrcpToLevel(100); /* until the headphones report theirs */
    return STATUS_SUCCESS;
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
