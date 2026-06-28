cmake_minimum_required(VERSION 3.16)
project(ppmux CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

add_executable(ppmux main.cpp client.cpp server.cpp)

# libuv: prefer a CMake config package; else fall back to pkg-config, which
# libuv1-dev (Ubuntu/Debian) provides as libuv.pc.
find_package(libuv CONFIG QUIET)
if(TARGET libuv::uv)
    target_link_libraries(ppmux PRIVATE libuv::uv)
elseif(TARGET libuv::uv_a)
    target_link_libraries(ppmux PRIVATE libuv::uv_a)
else()
    find_package(PkgConfig REQUIRED)
    pkg_check_modules(LIBUV REQUIRED IMPORTED_TARGET libuv)
    target_link_libraries(ppmux PRIVATE PkgConfig::LIBUV)
endif()

# libuv needs threads (and dl on Linux).
find_package(Threads REQUIRED)
target_link_libraries(ppmux PRIVATE Threads::Threads ${CMAKE_DL_LIBS})
