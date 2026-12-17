#!/usr/bin/env bash
# 在 GitHub Actions (ubuntu) 上用 Android NDK 交叉编译内置原生工具：
#   libffmpeg.so      -> 裁剪版 FFmpeg CLI（mp4/mpeg4/aac + rawvideo/wav，用于录制与合成片段）
#   libwhispercli.so  -> whisper.cpp CLI 静态可执行（用于梦话本地转写）
# 产物放到 libs/arm64-v8a/，由 buildozer 的 android.add_libs_arm64_v8a 打进 APK 的 lib/arm64-v8a/
set -euo pipefail

# 固定使用 NDK 25b（与 p4a 构建 APK 所用 NDK 一致，避免 runner 上其他 NDK 版本差异）
NDK="$HOME/.buildozer/android/platform/android-ndk-r25b"
if [ ! -d "$NDK" ] && [ -d "$HOME/.buildozer/android/platform/android-ndk-r25c" ]; then
  NDK="$HOME/.buildozer/android/platform/android-ndk-r25c"
fi
if [ ! -d "$NDK" ] && [ -n "${ANDROID_SDK_ROOT:-}" ] && [ -d "$ANDROID_SDK_ROOT/ndk/25.2.9519653" ]; then
  NDK="$ANDROID_SDK_ROOT/ndk/25.2.9519653"
fi
if [ ! -d "$NDK" ]; then
  echo ">>> NDK not found at $NDK, downloading android-ndk-r25b ..."
  mkdir -p "$HOME/.buildozer/android/platform"
  curl -fL --retry 3 -o /tmp/android-ndk-r25b.zip "https://dl.google.com/android/repository/android-ndk-r25b-linux.zip"
  unzip -q /tmp/android-ndk-r25b.zip -d "$HOME/.buildozer/android/platform/"
  rm -f /tmp/android-ndk-r25b.zip
  NDK="$HOME/.buildozer/android/platform/android-ndk-r25b"
fi
echo ">>> Using NDK: $NDK"
TOOLCHAIN="$NDK/toolchains/llvm/prebuilt/linux-x86_64"
API=24
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/libs/arm64-v8a"
BUILD="$ROOT/native-build"
mkdir -p "$OUT" "$BUILD"

# ---------------------------------------------------------------- whisper.cpp
if [ ! -f "$OUT/libwhispercli.so" ]; then
  echo ">>> Building whisper.cpp ..."
  rm -rf "$BUILD/whisper" "$BUILD/whisper-build"
  git clone --depth 1 --branch v1.7.4 https://github.com/ggml-org/whisper.cpp.git "$BUILD/whisper"
  cmake -S "$BUILD/whisper" -B "$BUILD/whisper-build" \
    -DCMAKE_TOOLCHAIN_FILE="$NDK/build/cmake/android.toolchain.cmake" \
    -DANDROID_ABI=arm64-v8a \
    -DANDROID_PLATFORM="android-${API}" \
    -DCMAKE_BUILD_TYPE=Release \
    -DBUILD_SHARED_LIBS=OFF \
    -DWHISPER_BUILD_TESTS=OFF \
    -DWHISPER_BUILD_SERVER=OFF \
    -DWHISPER_BUILD_EXAMPLES=ON \
    -DGGML_OPENMP=OFF
  cmake --build "$BUILD/whisper-build" --target whisper-cli -j"$(nproc)"
  cp "$BUILD/whisper-build/bin/whisper-cli" "$OUT/libwhispercli.so"
  chmod 755 "$OUT/libwhispercli.so"
fi
echo ">>> whisper deps:"
"$TOOLCHAIN/bin/llvm-readelf" -d "$OUT/libwhispercli.so" | grep NEEDED || true

# --------------------------------------------------------------------- ffmpeg
if [ ! -f "$OUT/libffmpeg.so" ]; then
  echo ">>> Building FFmpeg ..."
  rm -rf "$BUILD/ffmpeg-6.1.1" "$BUILD/ffmpeg.tar.xz"
  curl -fL --retry 3 -o "$BUILD/ffmpeg.tar.xz" "https://ffmpeg.org/releases/ffmpeg-6.1.1.tar.xz"
  tar -xf "$BUILD/ffmpeg.tar.xz" -C "$BUILD"
  cd "$BUILD/ffmpeg-6.1.1"
  ./configure \
    --prefix="$BUILD/ffmpeg-prefix" \
    --target-os=android --arch=aarch64 --cpu=armv8-a --enable-cross-compile \
    --sysroot="$TOOLCHAIN/sysroot" \
    --cc="$TOOLCHAIN/bin/aarch64-linux-android${API}-clang" \
    --cxx="$TOOLCHAIN/bin/aarch64-linux-android${API}-clang++" \
    --ar="$TOOLCHAIN/bin/llvm-ar" \
    --nm="$TOOLCHAIN/bin/llvm-nm" \
    --ranlib="$TOOLCHAIN/bin/llvm-ranlib" \
    --strip="$TOOLCHAIN/bin/llvm-strip" \
    --pkg-config=false \
    --disable-shared --enable-static --disable-doc --disable-debug --disable-symver \
    --disable-autodetect --disable-network --disable-asm --disable-iconv --disable-zlib \
    --disable-everything \
    --enable-ffmpeg --disable-ffplay --disable-ffprobe \
    --enable-protocol=file,pipe \
    --enable-demuxer=rawvideo,image2,wav,mov,mp4,m4a,aac \
    --enable-muxer=mp4,mov,wav,ipod \
    --enable-decoder=rawvideo,mjpeg,pcm_s16le,aac,mpeg4 \
    --enable-encoder=mpeg4,aac,pcm_s16le \
    --enable-parser=mpeg4video,aac,mjpeg \
    --enable-filter=scale,aresample,anull \
    --enable-swscale --enable-swresample --enable-pthreads
  make -j"$(nproc)" ffmpeg
  cp ffmpeg "$OUT/libffmpeg.so"
  chmod 755 "$OUT/libffmpeg.so"
  cd "$ROOT"
fi
echo ">>> ffmpeg deps:"
"$TOOLCHAIN/bin/llvm-readelf" -d "$OUT/libffmpeg.so" | grep NEEDED || true

ls -lh "$OUT"
file "$OUT/libwhispercli.so" "$OUT/libffmpeg.so" || true