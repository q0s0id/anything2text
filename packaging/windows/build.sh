#!/bin/bash
# Build a2t.exe on Linux with Wine + embeddable Windows Python + PyInstaller.
# Usage: WINEPREFIX=... PY="wine /path/to/py/python.exe" packaging/windows/build.sh
set -e
cd "$(dirname "$0")/../../"
${PY:-wine python.exe} -m PyInstaller --noconfirm --clean --onedir --name a2t \
  --collect-all a2t --collect-submodules a2t.formats \
  --exclude-module tkinter --console \
  --distpath build-win/dist --workpath build-win/work --specpath build-win \
  packaging/windows/a2t_entry.py
