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
    {
        LONG err;
        Out->AvrcpState = PeerAvrcpState(Ctx, &err);
        Out->AvrcpLastError = err;
    }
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
