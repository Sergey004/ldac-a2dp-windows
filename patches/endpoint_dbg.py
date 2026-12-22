#!/usr/bin/env python3
"""Run in the repo root: ldacsvc prints why an endpoint read failed."""
import pathlib, sys
p = pathlib.Path("service/sinks.cpp")
s = p.read_bytes().decode("utf-8").replace("\r\n", "\n")

def edit(old, new):
    global s
    if s.count(old) != 1:
        sys.exit(f"expected one match for {old!r}")
    s = s.replace(old, new)

edit("""        if (!GetOverlappedResult(handle_, &ov_, &n, FALSE))
            return false;  // device gone""",
     """        if (!GetOverlappedResult(handle_, &ov_, &n, FALSE)) {
            printf("endpoint read failed: win32 error %lu\\n", GetLastError());
            fflush(stdout);
            return false;  // device gone
        }""")
edit("""                             nullptr, &ov_) &&
            GetLastError() != ERROR_IO_PENDING)
            return false;""",
     """                             nullptr, &ov_) &&
            GetLastError() != ERROR_IO_PENDING) {
            printf("endpoint READ_PCM refused: win32 error %lu\\n", GetLastError());
            fflush(stdout);
            return false;
        }""")
p.write_bytes(s.replace("\n", "\r\n").encode("utf-8"))
print("OK")