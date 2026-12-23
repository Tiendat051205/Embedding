#!/usr/bin/env bash
# Cross-compile FFmpeg (h264_v4l2m2m + libx264 + libvmaf) for 64-bit Raspberry Pi OS.
# Run on an x86-64 PC with Docker.  SUITE must match the Pi: see VERSION_CODENAME in /etc/os-release
#   SUITE=bookworm ./build_ffmpeg_cross.sh      ->  ./ffmpeg-pi/{ffmpeg,ffprobe}
set -euo pipefail
SUITE="${SUITE:-bookworm}"
mkdir -p ffmpeg-pi
docker run --rm -i -v "$PWD/ffmpeg-pi:/out" "debian:$SUITE" bash -s <<'IN'
set -euo pipefail
dpkg --add-architecture arm64
apt-get update
apt-get install -y crossbuild-essential-arm64 git ca-certificates pkg-config meson ninja-build xxd nasm make libx264-dev:arm64
git clone --depth 1 -b v3.0.0 https://github.com/Netflix/vmaf /src/vmaf
cat > /tmp/cross.ini <<'INI'
[binaries]
c = 'aarch64-linux-gnu-gcc'
cpp = 'aarch64-linux-gnu-g++'
ar = 'aarch64-linux-gnu-ar'
strip = 'aarch64-linux-gnu-strip'
[host_machine]
system = 'linux'
cpu_family = 'aarch64'
cpu = 'cortex-a72'
endian = 'little'
INI
meson setup /tmp/vmaf /src/vmaf/libvmaf --cross-file /tmp/cross.ini --prefix /opt/arm --libdir lib \
  --buildtype release --default-library static -Denable_tests=false -Denable_docs=false
ninja -C /tmp/vmaf install
git clone --depth 1 -b n7.1.1 https://github.com/FFmpeg/FFmpeg /src/ffmpeg
cd /src/ffmpeg
export PKG_CONFIG_LIBDIR=/opt/arm/lib/pkgconfig:/usr/lib/aarch64-linux-gnu/pkgconfig
./configure --enable-cross-compile --arch=aarch64 --target-os=linux --cross-prefix=aarch64-linux-gnu- \
  --pkg-config=pkg-config --pkg-config-flags=--static --extra-libs="-lstdc++ -lm -lpthread" \
  --enable-gpl --enable-libx264 --enable-libvmaf --enable-v4l2-m2m --disable-doc --disable-ffplay
make -j"$(nproc)"
cp ffmpeg ffprobe /out/
IN
echo "Done: $PWD/ffmpeg-pi"
