#!/usr/bin/env python3
"""Run in the repo root: loopback source follows the endpoint's volume and mute."""
import pathlib, sys
p = pathlib.Path("service/capture.cpp")
s = p.read_bytes().decode("utf-8").replace("\r\n", "\n")

def edit(old, new):
    global s
    if s.count(old) != 1:
        sys.exit(f"expected one match for {old!r}")
    s = s.replace(old, new)

edit("#include <audioclient.h>\n", "#include <audioclient.h>\n#include <endpointvolume.h>\n")
edit("#include <chrono>\n", "#include <chrono>\n#include <cmath>\n")
edit('        return true;\n    }\n\n    uint32_t Rate() const override { return fmt_',
     '        // optional: without it the stream stays at full level\n'
     '        dev->Activate(__uuidof(IAudioEndpointVolume), CLSCTX_ALL, nullptr, (void **)volume_.GetAddressOf());\n'
     '        return true;\n    }\n\n    uint32_t Rate() const override { return fmt_')
edit("        for (;;) {\n            BYTE *data;\n", "        size_t first = out.size();\n        for (;;) {\n            BYTE *data;\n")
edit("                break;\n        }\n        return true;\n",
     "                break;\n        }\n"
     "        float db = 0.0f;\n        BOOL mute = FALSE;\n"
     "        if (volume_ && SUCCEEDED(volume_->GetMasterVolumeLevel(&db)) && SUCCEEDED(volume_->GetMute(&mute))) {\n"
     "            float gain = mute ? 0.0f : std::pow(10.0f, db / 20.0f);\n"
     "            for (size_t i = first; i < out.size(); i++)\n                out[i] *= gain;\n"
     "        }\n        return true;\n")
edit("    ComPtr<IAudioCaptureClient> capture_;\n", "    ComPtr<IAudioCaptureClient> capture_;\n    ComPtr<IAudioEndpointVolume> volume_;\n")
p.write_bytes(s.replace("\n", "\r\n").encode("utf-8"))
print("OK")