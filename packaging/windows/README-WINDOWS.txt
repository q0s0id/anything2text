anything2text (a2t) for Windows x64
===================================
Turns almost any file (q0s/q1s/q0v, MIDI, FLP, FLA/SWF, Unity, ISO/PSP, APK/IPA,
EXE/DLL, Office/PDF, fonts, archives, unknown .bin/.dat ...) into complete,
AI-readable JSON / Markdown / HTML. Nothing to install: unzip and run.

Quick start
-----------
* Web UI:   double-click  a2t-web.bat   (opens http://127.0.0.1:8765 ; upload up to 64 MB)
* Drag&drop: drop files onto  a2t-drop.bat  -> writes .json and .md next to each file
* Command line (cmd or PowerShell, in this folder):

    a2t.exe formats                         list all converters
    a2t.exe sniff song.mid                  which converter would be used
    a2t.exe convert song.mid                Markdown to the screen
    a2t.exe convert song.mid -f json --pretty -o out
    a2t.exe convert game.iso -f both -o out
    a2t.exe convert folder -o out --bundle  one report for a whole directory
    a2t.exe convert doc.pdf --password secret
    a2t.exe convert big.bin --summary-only
    a2t.exe convert movie.q0s -f all --extract parts   also dump embedded files
    a2t.exe serve --port 9000               web UI on another port
    a2t.exe convert --help                  all options

Notes
-----
* Everything runs locally; no network access is used.
* The exe is unsigned, so Windows SmartScreen may say "Windows protected your PC":
  click "More info" -> "Run anyway". Some antivirus tools also flag unsigned
  PyInstaller programs; the full source is the a2t Python package.
* The optional native q0dump helper is Linux-only; on Windows the built-in
  decoder is used (same output).
* Use `a2t.exe --version` to see the version.
