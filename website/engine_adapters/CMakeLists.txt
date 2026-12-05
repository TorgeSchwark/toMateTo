cmake_minimum_required(VERSION 3.16)
# Baut genau ein Engine-Programm "engine_uci". Wird von deploy_engine.py
# aufgerufen; braucht weder SFML noch das Haupt-CMake des Projekts.
project(tomateto_uci C CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

set(ENGINE "classic" CACHE STRING "classic | nnue")
set(NNUE_ACC_SIZE 256 CACHE STRING "Feature-transformer accumulator width")
set(NNUE_H1 128 CACHE STRING "Hidden layer 1 width")
set(NNUE_H2 32 CACHE STRING "Hidden layer 2 width")
set(NNUE_H3 32 CACHE STRING "Hidden layer 3 width")

# deploy_engine.py nennt den Projektordner: eine Website-Version unter
# runtime/releases/ liegt nicht neben ihm.
if(NOT DEFINED REPO)
  get_filename_component(REPO "${CMAKE_CURRENT_SOURCE_DIR}/../.." ABSOLUTE)
endif()

set(THREADS_PREFER_PTHREAD_FLAG ON)
find_package(Threads REQUIRED)

# Fuer die CPU optimieren, auf der gebaut wird (AVX2 auf dem PC, ARM auf dem
# Pi) - deshalb Versionen immer auf dem Zielrechner bauen.
include(CheckCXXCompilerFlag)
option(ENGINE_NATIVE "Optimize for the CPU of the build machine" ON)
if(ENGINE_NATIVE)
  check_cxx_compiler_flag(-march=native HAS_MARCH_NATIVE)
  if(HAS_MARCH_NATIVE)
    add_compile_options(-march=native)
  else()
    check_cxx_compiler_flag(-mcpu=native HAS_MCPU_NATIVE)
    if(HAS_MCPU_NATIVE)
      add_compile_options(-mcpu=native)
    endif()
  endif()
endif()
set(CMAKE_CXX_FLAGS_RELEASE "-O3 -DNDEBUG")
set(CMAKE_C_FLAGS_RELEASE "-O3 -DNDEBUG")

if(ENGINE STREQUAL "classic")
  set(ROOT "${REPO}")
elseif(ENGINE STREQUAL "nnue")
  set(ROOT "${REPO}/nnue-chess/engine")
else()
  message(FATAL_ERROR "ENGINE must be classic or nnue")
endif()
set(CORE "${ROOT}/toMateTo_engine")

set(SOURCES
  ${CORE}/move_generation/chess_board.cpp
  ${CORE}/move_generation/find_capture_moves.cpp
  ${CORE}/move_generation/move_stack.cpp
  ${CORE}/table_generation/knight_tables.cpp
  ${CORE}/table_generation/magic_king_tables.cpp
  ${CORE}/table_generation/magic_helper_functions.cpp
  ${CORE}/table_generation/magic_gen.cpp
  ${CORE}/table_generation/TT.cpp
  ${CORE}/toMateTo/eval.cpp
)

if(ENGINE STREQUAL "classic")
  add_executable(engine_uci classic_uci.cpp ${SOURCES} ${CORE}/toMateTo/toMateTo.cpp)
  target_include_directories(engine_uci PRIVATE ${ROOT} ${CORE})
else()
  set(FATHOM "${REPO}/nnue-chess/third_party/fathom/src")
  add_executable(engine_uci nnue_uci.cpp ${SOURCES}
    ${CORE}/toMateTo/toMateTo_nnue.cpp
    ${CORE}/toMateTo/tablebase.cpp
    ${FATHOM}/tbprobe.c)
  target_include_directories(engine_uci PRIVATE ${ROOT} ${CORE} ${REPO}/nnue-chess/include ${FATHOM})
  target_compile_definitions(engine_uci PRIVATE
    NNUE_ACC_SIZE=${NNUE_ACC_SIZE} NNUE_H1=${NNUE_H1} NNUE_H2=${NNUE_H2} NNUE_H3=${NNUE_H3}
    TB_NO_HELPER_API)
endif()

target_compile_definitions(engine_uci PRIVATE TABLE_DIR_PATH=".")
target_link_libraries(engine_uci PRIVATE Threads::Threads)
