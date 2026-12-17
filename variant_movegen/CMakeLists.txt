cmake_minimum_required(VERSION 3.16)
project(variant_movegen CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
# Portabel: keine CPU-spezifischen Flags - laeuft auf x86 und ARM (Pi).
if(MSVC)
  add_compile_options(/W3 /utf-8)
else()
  add_compile_options(-Wall -Wextra)
endif()

add_library(vmg STATIC src/movegen.cpp src/standard.cpp)

add_executable(vmg_cli src/main.cpp)
target_link_libraries(vmg_cli PRIVATE vmg)
# Die Website startet vmg_cli pro Anfrage: statisch gelinkt dauert das nur halb so
# lang (die C++-Bibliothek muss nicht erst geladen werden).
if(NOT MSVC AND NOT APPLE)
  include(CheckCXXSourceCompiles)
  set(CMAKE_REQUIRED_LINK_OPTIONS -static)
  check_cxx_source_compiles("#include <iostream>\nint main() { std::cout << 1; }" VMG_CAN_LINK_STATIC)
  if(VMG_CAN_LINK_STATIC)
    target_link_options(vmg_cli PRIVATE -static)
  endif()
endif()

add_executable(test_movegen tests/test_movegen.cpp)
target_link_libraries(test_movegen PRIVATE vmg)

enable_testing()
add_test(NAME movegen COMMAND test_movegen)
