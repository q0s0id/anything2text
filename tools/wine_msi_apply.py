"""Runs under a *Windows* Python (e.g. Wine + the embeddable python.exe): open an MSI read-only with msi.dll, apply a
transform (a file path, or ":Storage" for an embedded one) and export tables as IDT files.

  wine python.exe wine_msi_apply.py BASE.msi TRANSFORM|:storage OUTDIR [TABLE ...]     (no tables: every table)
Prints "apply=<rc>" and one "export <table>=<rc>" line per table. Used by tools/crosscheck_msi_transform.py."""
import ctypes
import os
import sys

msi = ctypes.windll.msi
h = ctypes.c_ulong()
rc = msi.MsiOpenDatabaseW(sys.argv[1], ctypes.c_wchar_p(None), ctypes.byref(h))
if rc:
    print(f"open={rc}")
    sys.exit(1)
print(f"apply={msi.MsiDatabaseApplyTransformW(h, sys.argv[2], 0)}")
out = os.path.abspath(sys.argv[3])
tables = sys.argv[4:]
if not tables:
    v = ctypes.c_ulong()
    msi.MsiDatabaseOpenViewW(h, "SELECT `Name` FROM `_Tables`", ctypes.byref(v))
    msi.MsiViewExecute(v, 0)
    rec = ctypes.c_ulong()
    while msi.MsiViewFetch(v, ctypes.byref(rec)) == 0:
        buf = ctypes.create_unicode_buffer(256)
        n = ctypes.c_ulong(256)
        msi.MsiRecordGetStringW(rec, 1, buf, ctypes.byref(n))
        tables.append(buf.value)
        msi.MsiCloseHandle(rec)
    msi.MsiCloseHandle(v)
for t in tables:
    print(f"export {t}={msi.MsiDatabaseExportW(h, t, out, t + '.idt')}")
msi.MsiCloseHandle(h)
