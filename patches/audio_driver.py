#!/usr/bin/env python3
"""Run in the repo root after ring_patch.py: adds driver/ra (PortCls endpoint, LdacAudio.sys)."""
import pathlib, subprocess, sys
RA = pathlib.Path("driver/ra")
COMMIT = "167ebc0e2c89fec570eec535fefdade72bd9e416"
if not RA.exists():
    subprocess.run(["git", "clone", "-q", "https://github.com/RafiMota/open-a2dp", str(RA)], check=True)
    subprocess.run(["git", "-C", str(RA), "checkout", "-q", COMMIT], check=True)
A = RA / "driver/oa2dpaudio"

(A / "bridge.cpp").write_text(r'''/* Replaces ring.c and control.cpp: PCM goes to LdacA2dp through the query interface. */
#include "oa2dpaudio.h"
#include "driver.h"
#include <initguid.h>
#include <devpkey.h>
#include "audio_if.h"

#define BRIDGE(r) ((LDACA2DP_AUDIO_IF *)(r)->UserVa)

static NTSTATUS QueryParent(PDEVICE_OBJECT Pdo, LDACA2DP_AUDIO_IF *Out)
{
    KEVENT done;
    IO_STATUS_BLOCK io = {};
    KeInitializeEvent(&done, NotificationEvent, FALSE);
    PIRP irp = IoBuildSynchronousFsdRequest(IRP_MJ_PNP, Pdo, NULL, 0, NULL, &done, &io);
    if (!irp)
        return STATUS_INSUFFICIENT_RESOURCES;
    irp->IoStatus.Status = STATUS_NOT_SUPPORTED;
    PIO_STACK_LOCATION sp = IoGetNextIrpStackLocation(irp);
    sp->MinorFunction = IRP_MN_QUERY_INTERFACE;
    sp->Parameters.QueryInterface.InterfaceType = &GUID_LDACA2DP_AUDIO_IF;
    sp->Parameters.QueryInterface.Size = sizeof(*Out);
    sp->Parameters.QueryInterface.Version = 1;
    sp->Parameters.QueryInterface.Interface = (PINTERFACE)Out;
    NTSTATUS status = IoCallDriver(Pdo, irp);
    if (status == STATUS_PENDING) {
        KeWaitForSingleObject(&done, Executive, KernelMode, FALSE, NULL);
        status = io.Status;
    }
    return status;
}

extern "C" NTSTATUS Oa2dpRingCreate(OA2DP_AUDIO_RING *r, ULONG rate, USHORT channels, USHORT format)
{
    UNREFERENCED_PARAMETER(rate);
    UNREFERENCED_PARAMETER(channels);
    UNREFERENCED_PARAMETER(format);
    OA2DP_AUDIO_DEVICE *dev = CONTAINING_RECORD(r, OA2DP_AUDIO_DEVICE, Ring);
    PVOID itf = ExAllocatePool2(POOL_FLAG_NON_PAGED, sizeof(LDACA2DP_AUDIO_IF), OA2DP_AUDIO_TAG);
    if (!itf)
        return STATUS_INSUFFICIENT_RESOURCES;
    NTSTATUS status = QueryParent(dev->Pdo, (LDACA2DP_AUDIO_IF *)itf);
    if (!NT_SUCCESS(status)) {
        ExFreePoolWithTag(itf, OA2DP_AUDIO_TAG);
        return status;
    }
    r->UserVa = itf;
    return STATUS_SUCCESS;
}

extern "C" VOID Oa2dpRingDestroy(OA2DP_AUDIO_RING *r)
{
    if (r->UserVa)
        ExFreePoolWithTag(r->UserVa, OA2DP_AUDIO_TAG);
    r->UserVa = NULL;
}

extern "C" BOOLEAN Oa2dpRingSetFormat(OA2DP_AUDIO_RING *r, ULONG rate, USHORT channels, USHORT format)
{
    UNREFERENCED_PARAMETER(rate);
    UNREFERENCED_PARAMETER(channels);
    UNREFERENCED_PARAMETER(format);
    UNREFERENCED_PARAMETER(r);
    return TRUE; /* the format is sent with the audio, see Oa2dpReportStream */
}

extern "C" VOID Oa2dpRingSetRunning(OA2DP_AUDIO_RING *r, BOOLEAN running)
{
    if (BRIDGE(r))
        BRIDGE(r)->SetRunning(BRIDGE(r)->Header.Context, running);
}

extern "C" VOID Oa2dpReportStream(OA2DP_AUDIO_DEVICE *dev, const OA2DP_FORMAT *f, BOOLEAN running)
{
    LDACA2DP_AUDIO_IF *i = BRIDGE(&dev->Ring);
    if (i && !running) /* stream opened or stopped: (re)announce the format */
        i->SetFormat(i->Header.Context, f->SampleRate, f->Channels, f->BitsPerSample);
}

extern "C" VOID Oa2dpRingPump(OA2DP_AUDIO_RING *r, const UCHAR *cyclic, ULONG cyclicBytes, ULONG pos,
                              ULONG frames, USHORT channels, USHORT bits)
{
    LDACA2DP_AUDIO_IF *i = BRIDGE(r);
    ULONG len = frames * channels * (bits / 8);
    if (!i || pos >= cyclicBytes || len > cyclicBytes)
        return;
    ULONG first = min(len, cyclicBytes - pos);
    i->Write(i->Header.Context, cyclic + pos, first);
    if (len > first)
        i->Write(i->Header.Context, cyclic, len - first);
}

/* Integer formats only: the parent has no float flag. Volume is the audio engine's. */
extern "C" VOID Oa2dpControlInit(OA2DP_AUDIO_DEVICE *dev)
{
    KeInitializeSpinLock(&dev->Lock);
    KeInitializeEvent(&dev->ControlLock, SynchronizationEvent, TRUE);
    dev->Formats.Count = 3;
    dev->Formats.Preferred = 0;
    dev->Formats.Formats[0] = { 48000, 2, 16 };
    dev->Formats.Formats[1] = { 48000, 2, 24 };
    dev->Formats.Formats[2] = { 96000, 2, 24 };
}

/* Show the headphones' name (bus description) instead of the INF one. */
extern "C" VOID Oa2dpLoadSettings(OA2DP_AUDIO_DEVICE *dev)
{
    WCHAR name[128] = {};
    ULONG got = 0;
    DEVPROPTYPE type;
    if (NT_SUCCESS(IoGetDevicePropertyData(dev->Pdo, &DEVPKEY_Device_BusReportedDeviceDesc, LOCALE_NEUTRAL, 0,
                                           sizeof(name) - sizeof(WCHAR), name, &got, &type)) && name[0])
        (VOID)IoSetDevicePropertyData(dev->Pdo, &DEVPKEY_Device_FriendlyName, LOCALE_NEUTRAL,
                                      PLUGPLAY_PROPERTY_PERSISTENT, DEVPROP_TYPE_STRING, got, name);
}

extern "C" VOID Oa2dpGetFormats(OA2DP_AUDIO_DEVICE *dev, OA2DP_FORMAT_LIST *out) { *out = dev->Formats; }

extern "C" BOOLEAN Oa2dpFormatListed(const OA2DP_FORMAT_LIST *list, const OA2DP_FORMAT *f)
{
    for (ULONG i = 0; i < list->Count; i++)
        if (list->Formats[i].SampleRate == f->SampleRate && list->Formats[i].Channels == f->Channels &&
            list->Formats[i].BitsPerSample == f->BitsPerSample)
            return TRUE;
    return FALSE;
}

extern "C" ULONG Oa2dpLatencyUs(OA2DP_AUDIO_DEVICE *) { return 200000; }
extern "C" VOID Oa2dpLock(PKEVENT lock)
{
    KeEnterCriticalRegion();
    KeWaitForSingleObject(lock, Executive, KernelMode, FALSE, NULL);
}
extern "C" VOID Oa2dpUnlock(PKEVENT lock)
{
    KeSetEvent(lock, IO_NO_INCREMENT, FALSE);
    KeLeaveCriticalRegion();
}
extern "C" NTSTATUS Oa2dpControlStart(OA2DP_AUDIO_DEVICE *) { return STATUS_SUCCESS; }
extern "C" VOID Oa2dpControlStop(OA2DP_AUDIO_DEVICE *) {}
extern "C" VOID Oa2dpControlRemove(OA2DP_AUDIO_DEVICE *dev) { Oa2dpRingDestroy(&dev->Ring); }
extern "C" BOOLEAN Oa2dpControlIsCreate(PIRP) { return FALSE; }
extern "C" BOOLEAN Oa2dpControlOwns(OA2DP_AUDIO_DEVICE *, PIRP) { return FALSE; }
extern "C" NTSTATUS Oa2dpControlDispatch(OA2DP_AUDIO_DEVICE *, PIRP) { return STATUS_INVALID_DEVICE_REQUEST; }
''', encoding="utf-8", newline="\r\n")

inf = (A / "oa2dpaudio.inf").read_text(encoding="utf-8")
inf = inf.replace("OA2DP\\Render", "LdacA2dp\\Audio").replace("oa2dpaudio", "LdacAudio")
inf = inf.replace('"OpenA2DP Bluetooth Headphones"', '"LDAC A2DP"')
(A / "LdacAudio.inx").write_text(inf, encoding="utf-8", newline="\r\n")

proj = pathlib.Path("driver/LdacA2dp/LdacA2dp.vcxproj").read_text(encoding="utf-8-sig")
start = proj.index("<ItemDefinitionGroup>")
head = proj[:start].replace("<RootNamespace>LdacA2dp", "<RootNamespace>LdacAudio")
head = head.replace("<DriverType>KMDF</DriverType>", "<DriverType>WDM</DriverType>")
head = head.replace("<DriverTargetPlatform>Universal", "<DriverTargetPlatform>Desktop")
head = head.replace(r"..\..\build\LdacA2dp", r"..\..\..\..\build\LdacAudio")
head = head.replace("<OutDir>", "<TargetName>LdacAudio</TargetName>\n    <OutDir>")
srcs = "".join(f'    <ClCompile Include="{n}.cpp" />\n' for n in
               ("adapter", "minwavert", "minwavertstream", "mintopo", "newdelete", "bridge"))
tail = rf'''<ItemDefinitionGroup>
    <ClCompile>
      <AdditionalIncludeDirectories>..\..\..\..\LdacA2dp;%(AdditionalIncludeDirectories)</AdditionalIncludeDirectories>
      <TreatWarningAsError>false</TreatWarningAsError>
    </ClCompile>
    <Link>
      <AdditionalDependencies>portcls.lib;stdunk.lib;ksguid.lib;%(AdditionalDependencies)</AdditionalDependencies>
    </Link>
    <Inf><TimeStamp>0.1.0.$([System.DateTime]::UtcNow.ToString("HHmm"))</TimeStamp></Inf>
  </ItemDefinitionGroup>
  <ItemGroup>
{srcs}  </ItemGroup>
  <ItemGroup>
    <Inf Include="LdacAudio.inx" />
  </ItemGroup>
  <Import Project="$(VCTargetsPath)\Microsoft.Cpp.targets" />
</Project>
'''
(A / "LdacAudio.vcxproj").write_text(head + tail, encoding="utf-8", newline="\r\n")

s = pathlib.Path("tools/stand/sign-driver.ps1").read_text(encoding="utf-8-sig")
s = s.replace(r"build\LdacA2dp\$Configuration\LdacA2dp", r"build\LdacAudio\$Configuration\LdacAudio")
s = s.replace("LdacA2dp.sys", "LdacAudio.sys").replace("ldaca2dp.cat", "ldacaudio.cat")
pathlib.Path("tools/stand/sign-audio.ps1").write_text(s, encoding="utf-8-sig")
print("OK")