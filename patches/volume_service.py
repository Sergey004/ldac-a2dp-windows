#!/usr/bin/env python3
"""Run in the repo root: the service moves Windows' endpoint volume when the headphones' knob is turned."""
import pathlib, sys
p = pathlib.Path("service/sinks.cpp")
s = p.read_bytes().decode("utf-8").replace("\r\n", "\n")

def edit(old, new):
    global s
    if new in s:
        return
    if s.count(old) != 1:
        sys.exit(f"expected one match for {old!r}")
    s = s.replace(old, new)

edit("#include <thread>\n",
     "#include <thread>\n#include <mmdeviceapi.h>\n#include <endpointvolume.h>\n#include <propsys.h>\n#include <wrl/client.h>\n")
edit("using Clock = std::chrono::steady_clock;\n",
     'using Clock = std::chrono::steady_clock;\nusing Microsoft::WRL::ComPtr;\n\n'
     '// The headphones turned their volume: set the slider of our render endpoint (the one whose\n'
     '// device enumerator is LDACA2DP). Windows passes the level back to the driver, which\n'
     '// recognises it as an echo and sends nothing.\n'
     'static void SyncWindowsVolume(double db, bool muted)\n{\n'
     '    static const PROPERTYKEY kEnumerator = { { 0xa45c254e, 0xdf1c, 0x4efd, { 0x80, 0x20, 0x67, 0xd1, 0x46, 0xa8, 0x50, 0xe0 } }, 24 };\n'
     '    CoInitializeEx(nullptr, COINIT_MULTITHREADED);  // S_FALSE/RPC_E_CHANGED_MODE: the thread already has COM\n'
     '    ComPtr<IMMDeviceEnumerator> en;\n'
     '    ComPtr<IMMDeviceCollection> all;\n'
     '    UINT count = 0;\n'
     '    if (FAILED(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&en))) ||\n'
     '        FAILED(en->EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE, &all)) || FAILED(all->GetCount(&count)))\n'
     '        return;\n'
     '    for (UINT i = 0; i < count; i++) {\n'
     '        ComPtr<IMMDevice> dev;\n'
     '        ComPtr<IPropertyStore> props;\n'
     '        PROPVARIANT pv;\n'
     '        PropVariantInit(&pv);\n'
     '        if (FAILED(all->Item(i, &dev)) || FAILED(dev->OpenPropertyStore(STGM_READ, &props)) ||\n'
     '            FAILED(props->GetValue(kEnumerator, &pv)))\n'
     '            continue;\n'
     '        bool ours = pv.vt == VT_LPWSTR && pv.pwszVal && _wcsicmp(pv.pwszVal, L"LDACA2DP") == 0;\n'
     '        PropVariantClear(&pv);\n'
     '        if (!ours)\n'
     '            continue;\n'
     '        ComPtr<IAudioEndpointVolume> vol;\n'
     '        if (SUCCEEDED(dev->Activate(__uuidof(IAudioEndpointVolume), CLSCTX_ALL, nullptr, (void **)vol.GetAddressOf()))) {\n'
     '            float lo = -63.5f, hi = 0.0f, step = 0.0f;\n'
     '            vol->GetVolumeRange(&lo, &hi, &step);\n'
     '            float level = (float)(db < lo ? lo : db > hi ? hi : db);\n'
     '            vol->SetMasterVolumeLevel(level, nullptr);\n'
     '            vol->SetMute(muted ? TRUE : FALSE, nullptr);\n'
     '            printf("volume: headphones set %.1f dB%s, Windows slider follows\\n", level, muted ? " muted" : "");\n'
     '            fflush(stdout);\n'
     '        }\n'
     '        return;\n'
     '    }\n'
     '}\n')
edit("                targetGain_ = g;\n",
     "                targetGain_ = g;\n"
     "                if (haveVolSeq_ && st.Reserved3 != volSeq_)\n"
     "                    SyncWindowsVolume(st.VolumeLevel / 65536.0, st.Muted != 0);\n"
     "                volSeq_ = st.Reserved3;\n"
     "                haveVolSeq_ = true;\n")
edit("    int absVolume_ = -1;\n", "    int absVolume_ = -1;\n    uint8_t volSeq_ = 0;\n    bool haveVolSeq_ = false;\n")
p.write_bytes(s.replace("\n", "\r\n").encode("utf-8"))
print("OK")