# Builds orbslam3_node against an ORB_SLAM3 tree already built by build_macos.sh.
#
#   cmake -S pose/orbslam3 -B build/orbslam3 -DORB_SLAM3_ROOT=$HOME/GodEyes-thirdparty/ORB_SLAM3
#   cmake --build build/orbslam3
#
# ORB_SLAM3 installs no CMake package config, so its headers and libraries are
# referenced by path, the same way its own Examples/ targets do.

cmake_minimum_required(VERSION 3.16)
project(orbslam3_node CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

set(ORB_SLAM3_ROOT "$ENV{HOME}/GodEyes-thirdparty/ORB_SLAM3" CACHE PATH
    "Root of a built ORB_SLAM3 checkout")
if(NOT EXISTS "${ORB_SLAM3_ROOT}/lib/libORB_SLAM3.dylib")
  message(FATAL_ERROR
      "libORB_SLAM3.dylib not found under ${ORB_SLAM3_ROOT}. "
      "Run pose/orbslam3/build_macos.sh first.")
endif()

# Homebrew's default opencv is 5.x and its default eigen is 5.x; ORB_SLAM3
# needs OpenCV 4 and Eigen 3.4, so pin both the way build_macos.sh does.
if(NOT OpenCV_DIR)
  execute_process(COMMAND brew --prefix opencv@4
                  OUTPUT_VARIABLE OPENCV4_PREFIX OUTPUT_STRIP_TRAILING_WHITESPACE)
  set(OpenCV_DIR "${OPENCV4_PREFIX}/lib/cmake/opencv4")
endif()
find_package(OpenCV 4 REQUIRED)

if(NOT EIGEN3_INCLUDE_DIR)
  file(GLOB EIGEN34_KEGS "/opt/homebrew/Cellar/eigen/3.4.*")
  list(GET EIGEN34_KEGS 0 EIGEN34_KEG)
  set(EIGEN3_INCLUDE_DIR "${EIGEN34_KEG}/include/eigen3")
endif()

# System.h reaches Viewer.h -> FrameDrawer.h -> ... -> DBoW2 and Pangolin headers,
# so this target needs their include paths even though it never calls into them.
if(NOT Pangolin_DIR)
  set(Pangolin_DIR "$ENV{HOME}/GodEyes-thirdparty/install/lib/cmake/Pangolin")
endif()
find_package(Pangolin REQUIRED)

execute_process(COMMAND brew --prefix boost
                OUTPUT_VARIABLE BOOST_PREFIX OUTPUT_STRIP_TRAILING_WHITESPACE)
# Pangolin's glplatform.h includes <GL/glew.h>, which lives in the Homebrew prefix.
execute_process(COMMAND brew --prefix
                OUTPUT_VARIABLE BREW_PREFIX OUTPUT_STRIP_TRAILING_WHITESPACE)

add_executable(orbslam3_node orbslam3_node.cc)

target_include_directories(orbslam3_node PRIVATE
  ${ORB_SLAM3_ROOT}
  ${ORB_SLAM3_ROOT}/include
  ${ORB_SLAM3_ROOT}/include/CameraModels
  ${ORB_SLAM3_ROOT}/Thirdparty/Sophus
  ${ORB_SLAM3_ROOT}/Thirdparty/DBoW2
  ${EIGEN3_INCLUDE_DIR}
  ${OpenCV_INCLUDE_DIRS}
  ${Pangolin_INCLUDE_DIRS}
  ${BOOST_PREFIX}/include
  ${BREW_PREFIX}/include
)

target_link_libraries(orbslam3_node PRIVATE
  ${ORB_SLAM3_ROOT}/lib/libORB_SLAM3.dylib
  ${OpenCV_LIBS}
  ${Pangolin_LIBRARIES}
)
