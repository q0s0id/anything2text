#!/bin/sh
# Build the small ELF test samples with the box's gcc (deterministic enough; checked in).
set -e
D="$(dirname "$0")/../tests/samples/exe"
mkdir -p "$D"
T=$(mktemp -d)
cat > "$T/lib.c" <<'C'
int a2t_counter = 3;
static int hidden(int x) { return x * 2; }
int a2t_add(int a, int b) { return hidden(a) + b + a2t_counter; }
C
cat > "$T/main.c" <<'C'
#include <stdio.h>
int a2t_add(int, int);
int main(int argc, char **argv) { printf("%d\n", a2t_add(argc, 1)); return 0; }
C
gcc -Os -shared -fPIC -Wl,-soname,liba2t.so.1 -Wl,--build-id=sha1 -o "$D/liba2t.so" "$T/lib.c"
gcc -Os -Wl,--build-id=sha1 -Wl,-rpath,'$ORIGIN/lib' -o "$D/hello.elf" "$T/main.c" "$D/liba2t.so"
strip --strip-debug "$D/hello.elf" "$D/liba2t.so"
rm -rf "$T"
ls -l "$D"
