cmake_minimum_required(VERSION 3.16)
project(generalized_nnue CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
if(MSVC)
  add_compile_options(/W3 /utf-8 /fp:fast /bigobj)
else()
  add_compile_options(-Wall -Wextra)
endif()
# Fuer die CPU optimieren, auf der gebaut wird (AVX2 auf dem PC, ARM auf dem
# Pi). Ein Cross-Compiler kennt "native" nicht - dann bleibt es weg.
include(CheckCXXCompilerFlag)
option(GNN_NATIVE "Optimize for the CPU of the build machine" ON)
if(GNN_NATIVE AND NOT MSVC)
  check_cxx_compiler_flag(-march=native HAS_MARCH_NATIVE)
  if(HAS_MARCH_NATIVE)
    add_compile_options(-march=native)
  endif()
endif()
if(MSVC)
  set(CMAKE_CXX_FLAGS_RELEASE "/O2 /DNDEBUG")
else()
  set(CMAKE_CXX_FLAGS_RELEASE "-O3 -ffast-math -DNDEBUG")
endif()

# Zugregeln: derselbe allgemeine Zuggenerator wie auf der Website (nur gelesen)
get_filename_component(VMG "${CMAKE_CURRENT_SOURCE_DIR}/../../variant_movegen/src" ABSOLUTE)

add_library(gnncore STATIC
  src/encoding.cpp src/tactics.cpp src/policy.cpp src/search.cpp src/levels.cpp src/analyse.cpp src/games.cpp
  ${VMG}/movegen.cpp ${VMG}/standard.cpp)
target_include_directories(gnncore PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src ${VMG})

find_package(Threads REQUIRED)
foreach(tool gen_data selfplay train train_policy match gnnue play bench insights puzzles)
  add_executable(${tool} src/${tool}.cpp)
  target_link_libraries(${tool} PRIVATE gnncore Threads::Threads)
endforeach()

# Messwerkzeug (Massstaebe, Patzerquote, Suchtiefe)
add_executable(arena src/arena.cpp src/players.cpp)
target_link_libraries(arena PRIVATE gnncore Threads::Threads)

add_executable(test_gnn tests/test_gnn.cpp)
target_link_libraries(test_gnn PRIVATE gnncore Threads::Threads)
enable_testing()
add_test(NAME generalized_nnue COMMAND test_gnn)
