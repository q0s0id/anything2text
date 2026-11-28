#!/bin/bash
# Build the signed release APK. Needs: JDK 17+, Android SDK (platform 35, build-tools 35), python3.13 on PATH (Chaquopy buildPython).
# Usage: ANDROID_HOME=/path/to/sdk KEYS=/workspace/releases/keys-android OUT=/workspace/releases packaging/android/build.sh
# The keystore (anything2text-release.jks + .pass) is NOT in git; it is generated once by keygen below if missing.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
KEYS="${KEYS:-/workspace/releases/keys-android}"
OUT="${OUT:-/workspace/releases}"
: "${ANDROID_HOME:?set ANDROID_HOME}"
if [ ! -f "$KEYS/anything2text-release.jks" ]; then
  mkdir -p "$KEYS"; chmod 700 "$KEYS"; umask 077
  head -c 24 /dev/urandom | base64 | tr -d '/+=' | head -c 24 > "$KEYS/anything2text-release.pass"
  keytool -genkeypair -keystore "$KEYS/anything2text-release.jks" -storetype PKCS12 -alias anything2text -keyalg RSA -keysize 4096 \
    -validity 10950 -storepass "$(cat "$KEYS/anything2text-release.pass")" -keypass "$(cat "$KEYS/anything2text-release.pass")" \
    -dname "CN=anything2text, O=q0s0id, C=PL" >/dev/null 2>&1
fi
export A2T_KEYSTORE="$KEYS/anything2text-release.jks" A2T_KS_PASS="$(cat "$KEYS/anything2text-release.pass")"
echo "sdk.dir=$ANDROID_HOME" > "$HERE/local.properties"
cd "$HERE"
./gradlew --no-daemon :app:assembleRelease
VER=$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' "$HERE/../../src/a2t/__init__.py")
mkdir -p "$OUT"
cp app/build/outputs/apk/release/app-release.apk "$OUT/anything2text-$VER-android.apk"
ls -l "$OUT/anything2text-$VER-android.apk"
