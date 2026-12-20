#!/bin/sh
# Run RastroMED checks with read-only code, no network and bounded resources.
set -eu
ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
mkdir -p "$ROOT/.local/home" "$ROOT/.local/tmp"
chmod 700 "$ROOT/.local" "$ROOT/.local/home" "$ROOT/.local/tmp"
exec timeout 180 prlimit --as=1073741824 --cpu=120 --nproc=2048 --fsize=16777216 -- \
 bwrap --unshare-all --die-with-parent --new-session \
 --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
 --dir /etc --ro-bind /etc/ld.so.cache /etc/ld.so.cache --proc /proc --dev /dev \
 --ro-bind "$ROOT" "$ROOT" --size 67108864 --tmpfs "$ROOT/.local" \
 --dir "$ROOT/.local/home" --dir "$ROOT/.local/tmp" \
 --clearenv --setenv HOME "$ROOT/.local/home" --setenv TMPDIR "$ROOT/.local/tmp" \
 --setenv PYTHONPATH "$ROOT" --setenv PYTHONDONTWRITEBYTECODE 1 \
 --setenv LC_ALL C.UTF-8 --setenv RASTROMED_SANDBOX 1 \
 --setenv PATH /usr/bin:/bin --chdir "$ROOT" \
 --remount-ro / --remount-ro /dev \
 /usr/bin/python3.13 "$@"
