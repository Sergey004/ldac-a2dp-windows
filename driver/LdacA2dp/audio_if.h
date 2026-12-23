/* Contract between LdacA2dp (parent) and the future PortCls child. */
#pragma once

DEFINE_GUID(GUID_LDACA2DP_AUDIO_IF,
    0x8f3a1c52, 0x4b7e, 0x4d19, 0xa6, 0x0b, 0x2e, 0x91, 0x5c, 0x7d, 0x40, 0xaf);

typedef struct _LDACA2DP_AUDIO_IF {
    INTERFACE Header;
    VOID (*SetFormat)(PVOID Ctx, ULONG Rate, USHORT Channels, USHORT Bits);
    VOID (*SetRunning)(PVOID Ctx, BOOLEAN Running);
    VOID (*Write)(PVOID Ctx, const UCHAR *Data, ULONG Length); /* <= DISPATCH_LEVEL */
    VOID (*SetVolume)(PVOID Ctx, LONG Level, ULONG Muted);     /* Windows -> headphones, PASSIVE */
    VOID (*GetVolume)(PVOID Ctx, LONG *Level, ULONG *Muted);
} LDACA2DP_AUDIO_IF;

VOID IfSetFormat(PVOID Context, ULONG Rate, USHORT Channels, USHORT Bits);
VOID IfSetRunning(PVOID Context, BOOLEAN Running);
VOID IfWrite(PVOID Context, const UCHAR *Data, ULONG Length);
VOID IfSetVolume(PVOID Context, LONG Level, ULONG Muted);
VOID IfGetVolume(PVOID Context, LONG *Level, ULONG *Muted);
