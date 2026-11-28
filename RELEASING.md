# Releasing anything2text

Releases are made by hand with the GitHub CLI. Version numbers follow `MAJOR.MINOR.PATCH`; tags are `vX.Y.Z`.

1. **Check the tree**: `git status` is clean, and `python3 -m pytest -q` passes.
2. **Bump the version** in `src/a2t/__init__.py` (`__version__`) and in `pyproject.toml` (`version`). Commit.
3. **Build the Windows zip** (Linux + Wine + embeddable Windows Python + PyInstaller):
   `WINEPREFIX=... PY="wine /path/to/python.exe" packaging/windows/build.sh`, then zip the `build-win/dist/a2t` folder
   with the launchers/README from `packaging/windows` as `anything2text-X.Y.Z-windows-x64.zip`.
   Smoke-test under Wine or on Windows: `a2t.exe formats`, and convert a sample file.
   Wine version matters: Debian's own `wine` 10.0 fails PyInstaller's resource step (`EndUpdateResourceW` error 0);
   WineHQ's `wine-stable` 11.0 (`/opt/wine-stable/bin`, needs i386 multiarch) works, with a fresh prefix and
   `WINEDLLOVERRIDES="mscoree,mshtml="` so the first boot does not wait on the Mono / Gecko install dialogs.
   The Windows Python's `site-packages/a2t` must be a fresh copy of `src/a2t` from the release commit.
4. **Build the Android APK**:
   `ANDROID_HOME=/path/to/sdk KEYS=/path/to/keys-android OUT=/path/to/releases packaging/android/build.sh`.
   Needs JDK 17+, Android SDK platform 35 / build-tools 35 and Python 3.13 on `PATH`.
   **Always use the same keystore** (`anything2text-release.jks` plus its `.pass` file in `KEYS`), otherwise Android
   refuses to install the new APK over the old one. The keystore is never committed; keep a backup of it somewhere safe.
   Output: `anything2text-X.Y.Z-android.apk`. Test it on an emulator.
5. **Checksums**: in the directory holding both files run
   `sha256sum anything2text-X.Y.Z-windows-x64.zip anything2text-X.Y.Z-android.apk > SHA256SUMS.txt`.
6. **Tag and publish**:
   ```bash
   git tag -a vX.Y.Z -m "anything2text X.Y.Z"
   git push origin master vX.Y.Z
   gh release create vX.Y.Z --title "anything2text X.Y.Z" --notes-file notes.md \
     anything2text-X.Y.Z-windows-x64.zip anything2text-X.Y.Z-android.apk SHA256SUMS.txt
   ```
   The notes should list what is new, the test count from a fresh run, the known caveats (unsigned exe, self-signed APK),
   and the commit the binaries were built from.
7. Never put tokens or keystores in the repository, git config or remote URLs (`gh auth setup-git` handles credentials).
