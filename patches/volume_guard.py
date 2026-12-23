#!/usr/bin/env python3
"""Run in the repo root after volume_driver.py (and trace_volume.py): Windows may not write the
headphones' volume while a connection is being set up or right after the headphones reported theirs."""
import pathlib, sys
P = pathlib.Path("driver/LdacA2dp")

def edit(name, old, new, marker=None):
    p = P / name
    s = p.read_bytes().decode("utf-8").replace("\r\n", "\n")
    if (marker or new) in s:
        return
    if s.count(old) != 1:
        sys.exit(f"{name}: expected one match for {old!r}")
    p.write_bytes(s.replace(old, new).replace("\n", "\r\n").encode("utf-8"))

T = 'DbgPrintEx(DPFLTR_IHVDRIVER_ID, DPFLTR_ERROR_LEVEL, "LdacA2dp: '

edit("driver.h", "    volatile LONG VolumeSeq; ",
     "    volatile LONGLONG VolumeQuietUntil; /* interrupt time (100 ns): Windows may not write the volume before it */\n    volatile LONG VolumeSeq; ",
     marker="VolumeQuietUntil;")

# a connection is being set up: 8 s of silence for Windows
edit("avrcp_glue.c", "VOID PeerA2dpConnected(_In_ PDEVICE_CONTEXT A2dp)\n{\n    KIRQL irql;\n    PEER *p;\n",
     "VOID PeerA2dpConnected(_In_ PDEVICE_CONTEXT A2dp)\n{\n    KIRQL irql;\n    PEER *p;\n\n"
     "    InterlockedExchange64(&A2dp->VolumeQuietUntil, (LONGLONG)KeQueryInterruptTime() + 8 * 10000000LL);\n",
     marker="InterlockedExchange64(&A2dp->VolumeQuietUntil")

# the headphones reported their volume: they are the truth, 3 s for Windows to catch up
edit("audio.c", "    InterlockedIncrement(&ctx->VolumeSeq);\n}",
     "    InterlockedExchange64(&ctx->VolumeQuietUntil, (LONGLONG)KeQueryInterruptTime() + 3 * 10000000LL);\n"
     "    InterlockedIncrement(&ctx->VolumeSeq);\n}",
     marker="VolumeQuietUntil, (LONGLONG)KeQueryInterruptTime() + 3")

edit("audio.c", "    Level = Level < LDACA2DP_VOLUME_MIN ? LDACA2DP_VOLUME_MIN : Level > 0 ? 0 : Level;\n    ctx->VolumeLevel = Level;\n",
     "    if ((LONGLONG)KeQueryInterruptTime() < ctx->VolumeQuietUntil) {\n"
     "        " + T + 'volume FROM Windows ignored (level %ld): connecting or the headphones just reported\\n", Level);\n'
     "        return;\n    }\n"
     "    Level = Level < LDACA2DP_VOLUME_MIN ? LDACA2DP_VOLUME_MIN : Level > 0 ? 0 : Level;\n    ctx->VolumeLevel = Level;\n",
     marker="volume FROM Windows ignored")
print("OK")