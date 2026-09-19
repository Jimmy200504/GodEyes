#!/usr/bin/env bash
# Build ORB_SLAM3 (UZ-SLAMLab) on macOS arm64 (Apple Silicon).
#
# Verified on: macOS 26.5 (Tahoe), Apple clang 21, CMake 4.0.3, arm64.
#
# Upstream targets Ubuntu + gcc + OpenCV 4.4 + Pangolin v0.6 + C++11. None of
# that combination exists on a current Mac, so this script installs known-good
# dependency versions and applies the source patches listed in PATCHES below.
#
# Everything lands outside the git repo, under $PREFIX, so the worktree stays clean.
#
# Usage:  bash pose/orbslam3/build_macos.sh
set -euo pipefail

PREFIX="${ORBSLAM3_PREFIX:-$HOME/GodEyes-thirdparty}"
SRC="$PREFIX/ORB_SLAM3"
PANGOLIN_SRC="$PREFIX/Pangolin"
INSTALL="$PREFIX/install"

# Homebrew's default `opencv` is 5.x, which ORB_SLAM3 does not support -> opencv@4 (keg-only).
# Homebrew's default `eigen` is now 5.x, which Sophus/g2o do not compile against -> pin the
# 3.4 keg explicitly. Both kegs can be installed side by side.
OPENCV_DIR="$(brew --prefix opencv@4)/lib/cmake/opencv4"
EIGEN_KEG="$(ls -d /opt/homebrew/Cellar/eigen/3.4.* | head -1)"
EIGEN_CMAKE_DIR="$EIGEN_KEG/share/eigen3/cmake"
BREW_INC="$(brew --prefix)/include"
BREW_LIB="$(brew --prefix)/lib"

# CMake 4 refuses `cmake_minimum_required(VERSION 2.x)`, which every ORB_SLAM3
# CMakeLists still declares. Rather than rewrite them all, opt back in.
COMMON_FLAGS=(
  -DCMAKE_BUILD_TYPE=Release
  -DCMAKE_POLICY_VERSION_MINIMUM=3.5
  -DCMAKE_CXX_STANDARD=17
  -DEigen3_DIR="$EIGEN_CMAKE_DIR"
)

echo "==> 1/6 Homebrew dependencies"
brew install opencv@4 glew boost

echo "==> 2/6 Pangolin v0.9.3"
# v0.6 (what upstream pins) does not build on arm64 with modern clang; v0.9.3 does.
[ -d "$PANGOLIN_SRC" ] || git clone --depth 1 --branch v0.9.3 \
  https://github.com/stevenlovegrove/Pangolin.git "$PANGOLIN_SRC"
cmake -S "$PANGOLIN_SRC" -B "$PANGOLIN_SRC/build" \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$INSTALL" \
  -DBUILD_EXAMPLES=OFF -DBUILD_TESTS=OFF -DBUILD_TOOLS=OFF \
  -DBUILD_PANGOLIN_PYTHON=OFF \
  -DBUILD_PANGOLIN_FFMPEG=OFF `# brew ffmpeg 8 dropped avcodec_close` \
  -DCMAKE_CXX_FLAGS="-Wno-error=vla-cxx-extension -Wno-vla-cxx-extension"
cmake --build "$PANGOLIN_SRC/build" -j 8 --target install

echo "==> 3/6 ORB_SLAM3 source"
[ -d "$SRC" ] || git clone --depth 1 https://github.com/UZ-SLAMLab/ORB_SLAM3.git "$SRC"

echo "==> 4/6 Patching for macOS / clang / C++17"
cd "$SRC"
# -march=native is not accepted by Apple clang on arm64.
sed -i '' 's/ -march=native//g' \
  CMakeLists.txt Thirdparty/DBoW2/CMakeLists.txt Thirdparty/g2o/CMakeLists.txt
# Pangolin 0.9 headers require C++17.
sed -i '' 's/-std=c++11/-std=c++17/g; s/-std=c++0x/-std=c++17/g' CMakeLists.txt
# <stdint-gcc.h> is a GCC internal header; libc++ has no such thing.
sed -i '' 's|#include <stdint-gcc.h>|#include <cstdint>|' Thirdparty/DBoW2/DBoW2/FORB.cpp
sed -i '' 's|#include<stdint-gcc.h>|#include<cstdint>|' src/ORBmatcher.cc
# libc++ removed the <tr1/*> headers and the std::tr1 namespace long ago.
find Thirdparty/g2o/g2o -type f \( -name '*.h' -o -name '*.hpp' -o -name '*.cpp' \) -print0 \
  | xargs -0 sed -i '' 's|<tr1/unordered_map>|<unordered_map>|g; s|<tr1/unordered_set>|<unordered_set>|g; s|<tr1/memory>|<memory>|g; s|std::tr1::|std::|g'
# C++17 forbids ++ on a bool. mnFullBAIdx is declared `bool` upstream (the name says
# counter, the type says flag); `= true` preserves the exact C++11 behaviour of ++.
sed -i '' 's/^        mnFullBAIdx++;/        mnFullBAIdx = true;/' src/LoopClosing.cc
# macOS builds .dylib, not .so.
sed -i '' 's|libDBoW2\.so|libDBoW2.dylib|; s|libg2o\.so|libg2o.dylib|' CMakeLists.txt

echo "==> 5/6 Thirdparty (DBoW2, g2o, Sophus) + vocabulary"
for dep in DBoW2 g2o Sophus; do
  cmake -S "$SRC/Thirdparty/$dep" -B "$SRC/Thirdparty/$dep/build" \
    "${COMMON_FLAGS[@]}" \
    -DOpenCV_DIR="$OPENCV_DIR" \
    -DBUILD_TESTS=OFF -DBUILD_EXAMPLES=OFF \
    -DCMAKE_CXX_FLAGS="-I$BREW_INC"
  cmake --build "$SRC/Thirdparty/$dep/build" -j 8
done
[ -f "$SRC/Vocabulary/ORBvoc.txt" ] || \
  tar -xzf "$SRC/Vocabulary/ORBvoc.txt.tar.gz" -C "$SRC/Vocabulary/"

echo "==> 6/6 ORB_SLAM3"
cmake -S "$SRC" -B "$SRC/build" \
  "${COMMON_FLAGS[@]}" \
  -DOpenCV_DIR="$OPENCV_DIR" \
  -DPangolin_DIR="$INSTALL/lib/cmake/Pangolin" \
  -DCMAKE_CXX_FLAGS="-I$BREW_INC -I$EIGEN_KEG/include/eigen3 -Wno-error=vla-cxx-extension" \
  -DCMAKE_SHARED_LINKER_FLAGS="-L$BREW_LIB" \
  -DCMAKE_EXE_LINKER_FLAGS="-L$BREW_LIB"
cmake --build "$SRC/build" -j 8

echo
echo "Done. Library: $SRC/lib/libORB_SLAM3.dylib"
echo "Examples:     $SRC/Examples/Monocular/"
