cmake_minimum_required(VERSION 3.16)
project(variant_movegen CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
# Portabel: keine CPU-spezifischen Flags - laeuft auf x86 und ARM (Pi).
add_compile_options(-Wall -Wextra)

add_library(vmg STATIC src/movegen.cpp src/standard.cpp)

add_executable(vmg_cli src/main.cpp)
target_link_libraries(vmg_cli PRIVATE vmg)

add_executable(test_movegen tests/test_movegen.cpp)
target_link_libraries(test_movegen PRIVATE vmg)

enable_testing()
add_test(NAME movegen COMMAND test_movegen)
