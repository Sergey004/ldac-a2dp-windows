#!/usr/bin/env python3
"""Run in the repo root after audio_driver.py: AVRCP absolute volume.
  parent  (LdacA2dp):  AVRCP + idle nodes back in the INF, volume <-> AVRCP taper, interface SetVolume/GetVolume
  child   (LdacAudio): volume + mute nodes in the topology (Windows stops scaling the PCM)
Idempotent."""
import pathlib, re, subprocess, sys

P = pathlib.Path("driver/LdacA2dp")
A = pathlib.Path("driver/ra/driver/oa2dpaudio")

def rd(p):
    return pathlib.Path(p).read_bytes().decode("utf-8-sig").replace("\r\n", "\n")

def wr(p, s):
    pathlib.Path(p).write_bytes(s.replace("\n", "\r\n").encode("utf-8"))

def edit(path, old, new, marker=None):
    s = rd(path)
    if (marker or new) in s:
        return
    if s.count(old) != 1:
        sys.exit(f"{path}: expected one match for {old!r}")
    wr(path, s.replace(old, new))

def git_show(path, marker):
    """The original file text: the newest commit whose version still contains `marker`
    (HEAD may already hold patched files)."""
    revs = ["HEAD"] + subprocess.run(["git", "log", "--format=%H", "-n", "60", "--", path],
                                     capture_output=True).stdout.decode().split()
    for rev in revs:
        r = subprocess.run(["git", "show", rev + ":" + path], capture_output=True)
        text = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
        if r.returncode == 0 and marker in text:
            return text
    sys.exit(f"{path}: no commit in the history has {marker!r}; re-clone the upstream repo and apply the patches in order")

# ---------------------------------------------------------------- parent: INF
inx = rd(P / "LdacA2dp.inx")
if "[LdacA2dp_Avrcp.NT]" not in inx:
    m = re.search(r"^(%LdacA2dp\.DeviceDesc% = LdacA2dp_Device, )(BTHENUM\\\{0000110b-[^\n]*)$", inx, flags=re.M)
    if not m:
        sys.exit("LdacA2dp.inx: the A2DP model line was not found")
    hw = m.group(2)
    models = (m.group(0) + "\n"
              "; its AVRCP: remote control (AVCTP, buttons, absolute volume) and the target record\n"
              "%LdacA2dp.AvrcpDesc% = LdacA2dp_Avrcp, " + hw.replace("0000110b", "0000110e") + "\n"
              "%LdacA2dp.IdleDesc%  = LdacA2dp_Idle,  " + hw.replace("0000110b", "0000110c"))
    inx = inx.replace(m.group(0), models)
    orig = git_show("driver/LdacA2dp/LdacA2dp.inx", "; ---- AVRCP: same driver")
    a, b = orig.index("; ---- AVRCP: same driver"), orig.index("; ---- audio endpoint")
    inx = inx.replace("\n[Strings]\n", "\n" + orig[a:b] + "[Strings]\n", 1)
    wr(P / "LdacA2dp.inx", inx)

# ---------------------------------------------------------------- parent: context and interface
edit(P / "driver.h", "    WDFWORKITEM VolumeWorkItem;\n",
     "    WDFWORKITEM VolumeWorkItem;\n    volatile LONG VolumeSeq;       /* +1 for every volume the headphones reported */\n"
     "    volatile LONG LastAvrcpVolume; /* last AVRCP value on the air (either way), -1 none */\n",
     marker="LastAvrcpVolume;")

edit(P / "audio_if.h", "    VOID (*Write)(PVOID Ctx, const UCHAR *Data, ULONG Length); /* <= DISPATCH_LEVEL */\n",
     "    VOID (*Write)(PVOID Ctx, const UCHAR *Data, ULONG Length); /* <= DISPATCH_LEVEL */\n"
     "    VOID (*SetVolume)(PVOID Ctx, LONG Level, ULONG Muted);     /* Windows -> headphones, PASSIVE */\n"
     "    VOID (*GetVolume)(PVOID Ctx, LONG *Level, ULONG *Muted);\n",
     marker="(*SetVolume)")
edit(P / "audio_if.h", "VOID IfWrite(PVOID Context, const UCHAR *Data, ULONG Length);\n",
     "VOID IfWrite(PVOID Context, const UCHAR *Data, ULONG Length);\n"
     "VOID IfSetVolume(PVOID Context, LONG Level, ULONG Muted);\n"
     "VOID IfGetVolume(PVOID Context, LONG *Level, ULONG *Muted);\n",
     marker="IfSetVolume(PVOID")
edit(P / "child.c", "    itf.Write = IfWrite;\n",
     "    itf.Write = IfWrite;\n    itf.SetVolume = IfSetVolume;\n    itf.GetVolume = IfGetVolume;\n",
     marker="itf.SetVolume")

# ---------------------------------------------------------------- parent: audio.c
au = rd(P / "audio.c")
if "AudioEvtVolumeWorkItem" not in au:
    orig = git_show("driver/LdacA2dp/audio.c", "---- volume:")
    taper = orig[orig.index("/* ---- volume:"):orig.index("static PDEVICE_CONTEXT ElementDevice")]
    code = taper + r'''
/* The headphones changed their volume (AVRCP): remember it; the service moves Windows' slider. */
VOID AudioEvtVolumeWorkItem(_In_ WDFWORKITEM WorkItem)
{
    PDEVICE_CONTEXT ctx = GetDeviceContext(WdfWorkItemGetParentObject(WorkItem));
    LONG v = InterlockedExchange(&ctx->RemoteVolume, -1);

    if (v < 0)
        return;
    InterlockedExchange(&ctx->LastAvrcpVolume, v);
    ctx->VolumeLevel = AudioAvrcpToLevel((UCHAR)v);
    InterlockedIncrement(&ctx->VolumeSeq);
}

/* Windows moved the endpoint volume: tell the headphones, unless they are already there. */
VOID IfSetVolume(PVOID Context, LONG Level, ULONG Muted)
{
    PDEVICE_CONTEXT ctx = (PDEVICE_CONTEXT)Context;
    LONG avrcp, last;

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

'''
    au = au.replace("NTSTATUS AudioCreate(_In_ PDEVICE_CONTEXT Ctx)", code + "NTSTATUS AudioCreate(_In_ PDEVICE_CONTEXT Ctx)", 1)
    old = "    return WdfIoQueueCreate(Ctx->Device, &queueConfig, WDF_NO_OBJECT_ATTRIBUTES, &Ctx->PcmReadQueue);\n}"
    if au.count(old) != 1:
        sys.exit("audio.c: AudioCreate tail not found (was ring_patch.py applied?)")
    au = au.replace(old, r'''    status = WdfIoQueueCreate(Ctx->Device, &queueConfig, WDF_NO_OBJECT_ATTRIBUTES, &Ctx->PcmReadQueue);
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
}''')
    old = "    Out->AbsoluteVolume = PeerAbsoluteVolume(Ctx);\n"
    if au.count(old) != 1:
        sys.exit("audio.c: AudioFillStatus not found")
    au = au.replace(old, old + "    Out->Reserved3 = (UINT8)Ctx->VolumeSeq; /* changes when the headphones report a volume */\n")
    wr(P / "audio.c", au)

# ---------------------------------------------------------------- child: bridge.cpp, topology
edit(A / "bridge.cpp", "#define BRIDGE(r)", "LDACA2DP_AUDIO_IF *g_Parent; /* the topology's volume handlers talk to the parent through it */\n\n#define BRIDGE(r)",
     marker="LDACA2DP_AUDIO_IF *g_Parent;")
edit(A / "bridge.cpp", "    r->UserVa = itf;\n", "    r->UserVa = itf;\n    g_Parent = (LDACA2DP_AUDIO_IF *)itf;\n", marker="g_Parent = (LDACA2DP_AUDIO_IF *)itf;")
edit(A / "bridge.cpp", "    if (r->UserVa)\n        ExFreePoolWithTag(", "    g_Parent = NULL;\n    if (r->UserVa)\n        ExFreePoolWithTag(", marker="    g_Parent = NULL;\n")

tt = rd(A / "toptable.h")
if "Oa2dpVolumeProps" not in tt:
    a = tt.index("static PCCONNECTION_DESCRIPTOR")
    tt = tt[:a] + r'''#define OA2DP_TOPO_NODE_VOLUME 0
#define OA2DP_TOPO_NODE_MUTE   1

NTSTATUS Oa2dpPropertyVolume(_In_ PPCPROPERTY_REQUEST PropertyRequest);
NTSTATUS Oa2dpPropertyMute(_In_ PPCPROPERTY_REQUEST PropertyRequest);

static PCPROPERTY_ITEM Oa2dpVolumeProps[] =
{
    { &KSPROPSETID_Audio, KSPROPERTY_AUDIO_VOLUMELEVEL,
      KSPROPERTY_TYPE_GET | KSPROPERTY_TYPE_SET | KSPROPERTY_TYPE_BASICSUPPORT, Oa2dpPropertyVolume }
};
static PCPROPERTY_ITEM Oa2dpMuteProps[] =
{
    { &KSPROPSETID_Audio, KSPROPERTY_AUDIO_MUTE,
      KSPROPERTY_TYPE_GET | KSPROPERTY_TYPE_SET | KSPROPERTY_TYPE_BASICSUPPORT, Oa2dpPropertyMute }
};
static PCAUTOMATION_TABLE Oa2dpVolumeAuto =
{
    sizeof(PCPROPERTY_ITEM), RTL_NUMBER_OF(Oa2dpVolumeProps), Oa2dpVolumeProps, 0, 0, NULL, 0, 0, NULL, 0
};
static PCAUTOMATION_TABLE Oa2dpMuteAuto =
{
    sizeof(PCPROPERTY_ITEM), RTL_NUMBER_OF(Oa2dpMuteProps), Oa2dpMuteProps, 0, 0, NULL, 0, 0, NULL, 0
};
static PCNODE_DESCRIPTOR Oa2dpTopoNodes[] =
{
    { 0, &Oa2dpVolumeAuto, &KSNODETYPE_VOLUME, NULL },
    { 0, &Oa2dpMuteAuto,   &KSNODETYPE_MUTE,   NULL }
};

static PCCONNECTION_DESCRIPTOR Oa2dpTopoMiniportConnections[] =
{
    { PCFILTER_NODE,            OA2DP_TOPO_PIN_IN,     OA2DP_TOPO_NODE_VOLUME, 1 },
    { OA2DP_TOPO_NODE_VOLUME,   0,                     OA2DP_TOPO_NODE_MUTE,   1 },
    { OA2DP_TOPO_NODE_MUTE,     0,                     PCFILTER_NODE,          OA2DP_TOPO_PIN_OUT }
};

static PCFILTER_DESCRIPTOR Oa2dpTopoMiniportFilterDescriptor =
{
    0,                                              // Version
    NULL,                                           // AutomationTable
    sizeof(PCPIN_DESCRIPTOR),                       // PinSize
    RTL_NUMBER_OF(Oa2dpTopoMiniportPins),           // PinCount
    Oa2dpTopoMiniportPins,                          // Pins
    sizeof(PCNODE_DESCRIPTOR),                      // NodeSize
    RTL_NUMBER_OF(Oa2dpTopoNodes),                  // NodeCount
    Oa2dpTopoNodes,                                 // Nodes
    RTL_NUMBER_OF(Oa2dpTopoMiniportConnections),    // ConnectionCount
    Oa2dpTopoMiniportConnections,                   // Connections
    0,                                              // CategoryCount
    NULL                                            // Categories
};
'''
    wr(A / "toptable.h", tt)

mt = rd(A / "mintopo.cpp")
if "Oa2dpPropertyVolume" not in mt:
    mt = mt.replace('#include "toptable.h"\n', '#include "audio_if.h"\n#include "toptable.h"\n', 1) if '#include "audio_if.h"' not in mt else mt
    mt += r'''
/* ---- volume and mute: hardware controls, the level goes to the headphones through LdacA2dp ---- */
#ifndef VT_I4
#define VT_I4 3
#endif
#ifndef VT_BOOL
#define VT_BOOL 11
#endif

extern LDACA2DP_AUDIO_IF *g_Parent;

#define OA2DP_VOLUME_MIN  (-63 * 65536 - 32768) /* -63.5 dB, 1/65536 dB */
#define OA2DP_VOLUME_STEP 32768                 /* 0.5 dB */

static NTSTATUS BasicSupport(_In_ PPCPROPERTY_REQUEST Request, _In_ BOOLEAN Range)
{
    ULONG size = sizeof(KSPROPERTY_DESCRIPTION) + (Range ? sizeof(KSPROPERTY_MEMBERSHEADER) + sizeof(KSPROPERTY_STEPPING_LONG) : 0);

    if (Request->ValueSize >= sizeof(KSPROPERTY_DESCRIPTION)) {
        PKSPROPERTY_DESCRIPTION d = (PKSPROPERTY_DESCRIPTION)Request->Value;

        d->AccessFlags = KSPROPERTY_TYPE_BASICSUPPORT | KSPROPERTY_TYPE_GET | KSPROPERTY_TYPE_SET;
        d->DescriptionSize = size;
        d->PropTypeSet.Set = KSPROPTYPESETID_General;
        d->PropTypeSet.Id = Range ? VT_I4 : VT_BOOL;
        d->PropTypeSet.Flags = 0;
        d->MembersListCount = Range ? 1 : 0;
        d->Reserved = 0;
        if (Range && Request->ValueSize >= size) {
            PKSPROPERTY_MEMBERSHEADER h = (PKSPROPERTY_MEMBERSHEADER)(d + 1);
            PKSPROPERTY_STEPPING_LONG s = (PKSPROPERTY_STEPPING_LONG)(h + 1);

            h->MembersFlags = KSPROPERTY_MEMBER_STEPPEDRANGES;
            h->MembersSize = sizeof(KSPROPERTY_STEPPING_LONG);
            h->MembersCount = 1;
            h->Flags = 0;
            s->Bounds.SignedMinimum = OA2DP_VOLUME_MIN;
            s->Bounds.SignedMaximum = 0;
            s->SteppingDelta = OA2DP_VOLUME_STEP;
            s->Reserved = 0;
            Request->ValueSize = size;
        } else {
            Request->ValueSize = sizeof(KSPROPERTY_DESCRIPTION);
        }
        return STATUS_SUCCESS;
    }
    if (Request->ValueSize >= sizeof(ULONG)) {
        *(PULONG)Request->Value = KSPROPERTY_TYPE_BASICSUPPORT | KSPROPERTY_TYPE_GET | KSPROPERTY_TYPE_SET;
        Request->ValueSize = sizeof(ULONG);
        return STATUS_SUCCESS;
    }
    return STATUS_BUFFER_TOO_SMALL;
}

static VOID ParentVolume(_Out_ LONG *Level, _Out_ ULONG *Muted)
{
    LDACA2DP_AUDIO_IF *p = g_Parent;

    *Level = -20 * 65536; /* before the headphones are known: the INF's default */
    *Muted = 0;
    if (p)
        p->GetVolume(p->Header.Context, Level, Muted);
}

NTSTATUS Oa2dpPropertyVolume(_In_ PPCPROPERTY_REQUEST Request)
{
    LONG level;
    ULONG muted;

    if (Request->Verb & KSPROPERTY_TYPE_BASICSUPPORT)
        return BasicSupport(Request, TRUE);
    if (!Request->Value || Request->ValueSize < sizeof(LONG))
        return STATUS_BUFFER_TOO_SMALL;
    ParentVolume(&level, &muted);
    if (Request->Verb & KSPROPERTY_TYPE_GET) {
        *(PLONG)Request->Value = level;
        Request->ValueSize = sizeof(LONG);
        return STATUS_SUCCESS;
    }
    if (Request->Verb & KSPROPERTY_TYPE_SET) {
        level = *(PLONG)Request->Value;
        level = level < OA2DP_VOLUME_MIN ? OA2DP_VOLUME_MIN : level > 0 ? 0 : level;
        if (g_Parent)
            g_Parent->SetVolume(g_Parent->Header.Context, level, muted);
        return STATUS_SUCCESS;
    }
    return STATUS_INVALID_PARAMETER;
}

NTSTATUS Oa2dpPropertyMute(_In_ PPCPROPERTY_REQUEST Request)
{
    LONG level;
    ULONG muted;

    if (Request->Verb & KSPROPERTY_TYPE_BASICSUPPORT)
        return BasicSupport(Request, FALSE);
    if (!Request->Value || Request->ValueSize < sizeof(LONG))
        return STATUS_BUFFER_TOO_SMALL;
    ParentVolume(&level, &muted);
    if (Request->Verb & KSPROPERTY_TYPE_GET) {
        *(PLONG)Request->Value = muted != 0;
        Request->ValueSize = sizeof(LONG);
        return STATUS_SUCCESS;
    }
    if (Request->Verb & KSPROPERTY_TYPE_SET) {
        if (g_Parent)
            g_Parent->SetVolume(g_Parent->Header.Context, level, *(PLONG)Request->Value != 0);
        return STATUS_SUCCESS;
    }
    return STATUS_INVALID_PARAMETER;
}
'''
    wr(A / "mintopo.cpp", mt)

inf = rd(A / "LdacAudio.inx")
if "Default_VolumeInDb" not in inf:
    old = "HKR,EP\\0,%PKEY_AudioEndpoint_Supports_EventDriven_Mode%,0x00010001,0x1\n"
    if inf.count(old) < 1:
        sys.exit("LdacAudio.inx: endpoint registry lines not found")
    # only the topology interface decides the endpoint's initial volume
    i = inf.index("[Oa2dpAudio.I.Topology.AddReg]")
    j = inf.index(old, i) + len(old)
    inf = inf[:j] + "; a new endpoint starts at -20 dB (~25 %), not at full volume: the level goes to the headphones\nHKR,EP\\0,%PKEY_AudioEndpoint_Default_VolumeInDb%,0x00010001,0xFFEC0000\n" + inf[j:]
    inf = inf.replace('PKEY_AudioEndpoint_Association ', 'PKEY_AudioEndpoint_Default_VolumeInDb        = "{1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E},9"\nPKEY_AudioEndpoint_Association ', 1)
    wr(A / "LdacAudio.inx", inf)
print("OK")