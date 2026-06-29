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

# mbedTLS (2.x or 3.x): the only new dependency. Provides TLS for the tunnel plus
# the SHA-1/Base64 used by the WebSocket handshake (ws.hpp). Prefer the CMake config
# package (shipped by 3.x); else link the three libs by name — Ubuntu's
# libmbedtls-dev (2.28) has no config package but find_library locates the .so.
find_package(MbedTLS CONFIG QUIET)
if(TARGET MbedTLS::mbedtls)
    target_link_libraries(ppmux PRIVATE MbedTLS::mbedtls MbedTLS::mbedx509 MbedTLS::mbedcrypto)
else()
    find_library(MBEDTLS_LIB    mbedtls    REQUIRED)
    find_library(MBEDX509_LIB   mbedx509   REQUIRED)
    find_library(MBEDCRYPTO_LIB mbedcrypto REQUIRED)
    target_link_libraries(ppmux PRIVATE ${MBEDTLS_LIB} ${MBEDX509_LIB} ${MBEDCRYPTO_LIB})
endif()

# libuv needs threads (and dl on Linux).
find_package(Threads REQUIRED)
target_link_libraries(ppmux PRIVATE Threads::Threads ${CMAKE_DL_LIBS})
