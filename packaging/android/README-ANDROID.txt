anything2text for Android  (version in the file name; package com.q0s0id.anything2text)
=====================================================================================

The same anything2text tool as on the desktop (all 103 converters, JSON/Markdown/HTML output, lossless raw-byte
fallbacks), running fully offline on the phone. No account, no network traffic: the only socket is the app's own
loopback web server (127.0.0.1:8765) that its WebView talks to.

Install
-------
1. Copy anything2text-<version>-android.apk to the phone (or `adb install anything2text-<version>-android.apk`).
2. Allow "Install unknown apps" for your file manager/browser when Android asks.
3. Open "anything2text". First launch takes a few seconds (the embedded Python unpacks itself).

Requires Android 7.0+ (API 24) and a 64-bit ARM phone (arm64-v8a). An x86_64 build of the Python runtime is
included too, for emulators / Chromebooks. ~22 MB APK, ~60 MB installed.

Use
---
* Tap the dashed box -> pick any file (up to 64 MB, the UI limit) -> Convert. Choose Markdown / JSON / HTML,
  "summary only", and a password for protected PDFs / Office files, just like the desktop web UI.
* Save to Downloads: writes <name>.md / .json / .html into the phone's Downloads folder (Android 10+; on Android 7-9
  a "save as" dialog opens instead). Share: opens the Android share sheet with the output file. Copy: clipboard
  (outputs over ~1 MB are too big for Android's clipboard; use Save or Share).
* From any other app: "Share" or "Open with" -> anything2text. The file is converted right away.

Notes
-----
* The app is unsigned by Google Play; it is signed with a self-generated release key (so updates must come from the
  same key). Android may show an "unknown developer" warning.
* Big conversions run on the phone's CPU in pure Python: a 60 MB unknown binary takes ~30 s on an emulator with a
  fast host CPU; expect slower on phones. Keep the app in the foreground while converting (Android may kill a
  backgrounded app mid-conversion).
* Optional native helpers used by the desktop tool (e.g. the q0dump Rust bridge) are not shipped; the pure-Python
  decoders are used instead (they are the primary path anyway).
* No armeabi-v7a/x86 build: the Python runtime (Chaquopy) only provides 32-bit ABIs up to Python 3.11, and this app
  uses Python 3.13 (which also supports 16 KB-page devices).

Building (Linux)
----------------
  JDK 17+, Android SDK (platform 35, build-tools 35.0.1), python3.13 on PATH
  ANDROID_HOME=/path/to/sdk packaging/android/build.sh
  -> /workspace/releases/anything2text-<version>-android.apk  (signed with $KEYS/anything2text-release.jks;
     the keystore is created on first run and is never committed)

Layout: Gradle + Chaquopy 17.2 (Python 3.13). app/src/main/python/a2t_android.py starts the unchanged a2t.web server
in a thread and patches the page at runtime (mobile viewport, save/share/copy hooks, file intake);
MainActivity.java is the WebView host (file chooser, MediaStore save, share sheet, Open-with/Share-to intents).
The a2t package itself is copied unchanged from src/ at build time.
