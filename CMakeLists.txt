cmake_minimum_required(VERSION 3.13)

## Version Configuration.
## Define e.g. 0.72 as major 0 and minor 72
set(VERSION_MAJOR 0)
set(VERSION_MINOR 81)

## Release Type Selection
option(DH_DEBUG "Build a debug version" OFF)
option(DH_DEBUG_CDC_FLASH "Enable CDC command to trigger bootloader mode" OFF)

## Hardware Configuration
set(DP_PIN_DEFAULT 14 CACHE STRING "Default USB D+ Pin Number")
set(PIO_USE_TINYUSB 1 CACHE STRING "Make TinyUSB Manage the PIO USB Port")
set(PICO_BOARD "pico")

## Pico SDK Configuration
set(PICO_SDK_FETCH_FROM_GIT off)
if (NOT DEFINED PICO_SDK_PATH)
  if (DEFINED ENV{PICO_SDK_PATH} AND EXISTS "$ENV{PICO_SDK_PATH}")
    set(PICO_SDK_PATH "$ENV{PICO_SDK_PATH}")
  elseif (EXISTS "C:/tools/pico-sdk-2.3.1")
    set(PICO_SDK_PATH "C:/tools/pico-sdk-2.3.1")
  else()
    set(PICO_SDK_PATH ${CMAKE_CURRENT_LIST_DIR}/pico-sdk)
  endif()
endif()
if (NOT DEFINED picotool_DIR)
  if (DEFINED ENV{picotool_DIR} AND EXISTS "$ENV{picotool_DIR}")
    set(picotool_DIR "$ENV{picotool_DIR}")
  elseif (EXISTS "C:/tools/picotool-2.3.1/picotool")
    set(picotool_DIR "C:/tools/picotool-2.3.1/picotool")
  endif()
endif()
set(SRC_DIR ${CMAKE_CURRENT_LIST_DIR}/src)
if (EXISTS "${PICO_SDK_PATH}/external/pico_sdk_import.cmake")
  include(${PICO_SDK_PATH}/external/pico_sdk_import.cmake)
else()
  include(${PICO_SDK_PATH}/pico_sdk_import.cmake)
endif()

## Project Setup
project(deskhop_project C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)
set(PICO_COPY_TO_RAM 1)

## Compiler Flags
set(CMAKE_C_FLAGS "-Ofast -Wall -mcpu=cortex-m0plus -mtune=cortex-m0plus -fstack-usage")

## Initialize Pico SDK
pico_sdk_init()

## PIO USB Library Setup
if (NOT DEFINED PICO_PIO_USB_DIR)
  if (DEFINED ENV{PICO_PIO_USB_DIR} AND EXISTS "$ENV{PICO_PIO_USB_DIR}")
    set(PICO_PIO_USB_DIR "$ENV{PICO_PIO_USB_DIR}")
  elseif (EXISTS "C:/tools/Pico-PIO-USB-0.7.3")
    set(PICO_PIO_USB_DIR "C:/tools/Pico-PIO-USB-0.7.3")
  else()
    set(PICO_PIO_USB_DIR ${CMAKE_CURRENT_LIST_DIR}/Pico-PIO-USB)
  endif()
endif()

add_library(Pico-PIO-USB STATIC
  ${PICO_PIO_USB_DIR}/src/pio_usb.c
  ${PICO_PIO_USB_DIR}/src/pio_usb_host.c
  ${PICO_PIO_USB_DIR}/src/usb_crc.c
)
pico_generate_pio_header(Pico-PIO-USB ${PICO_PIO_USB_DIR}/src/usb_tx.pio)
pico_generate_pio_header(Pico-PIO-USB ${PICO_PIO_USB_DIR}/src/usb_rx.pio)

target_link_libraries(Pico-PIO-USB PRIVATE
  pico_stdlib
  pico_multicore
  hardware_pio
  hardware_dma
)
target_include_directories(Pico-PIO-USB PRIVATE ${PICO_PIO_USB_DIR}/src ${PICO_PIO_USB_DIR})

## Source Files
set(COMMON_SOURCES
  ${SRC_DIR}/usb_descriptors.c
  ${SRC_DIR}/defaults.c
  ${SRC_DIR}/constants.c
  ${SRC_DIR}/protocol.c
  ${SRC_DIR}/hid_parser.c
  ${SRC_DIR}/hid_report.c
  ${SRC_DIR}/utils.c
  ${SRC_DIR}/handlers.c
  ${SRC_DIR}/setup.c
  ${SRC_DIR}/keyboard.c
  ${SRC_DIR}/mouse.c
  ${SRC_DIR}/tasks.c
  ${SRC_DIR}/led.c
  ${SRC_DIR}/uart.c
  ${SRC_DIR}/usb.c
  ${SRC_DIR}/diag.c
  ${SRC_DIR}/main.c
  ${SRC_DIR}/ramdisk.c
  ${PICO_TINYUSB_PATH}/src/portable/raspberrypi/pio_usb/dcd_pio_usb.c
  ${PICO_TINYUSB_PATH}/src/portable/raspberrypi/pio_usb/hcd_pio_usb.c
)

## Include Directories
set(COMMON_INCLUDES
  ${SRC_DIR}/include
  ${PICO_PIO_USB_DIR}/src
)

## Library Dependencies
set(COMMON_LINK_LIBRARIES
  pico_stdlib
  pico_flash
  hardware_exception
  hardware_flash
  hardware_uart
  hardware_gpio
  hardware_pio
  hardware_dma

  tinyusb_device 
  tinyusb_host
  pico_multicore
  pico_unique_id
  pico_bootsel_via_double_reset
  Pico-PIO-USB
)
set(binary deskhop)

## Disk Image Configuration
# This assembles disk.S, then updates the elf section in post-build
# With the disk FAT image binary in /disk/disk.img 

set(DISK_ASM "${CMAKE_CURRENT_LIST_DIR}/disk/disk.S")
set(DISK_BIN "${CMAKE_CURRENT_LIST_DIR}/disk/disk.img")
set_property(SOURCE ${DISK_ASM} APPEND PROPERTY COMPILE_OPTIONS "-x" "assembler-with-cpp")

add_executable(${binary} ${DISK_ASM})

target_sources(${binary} PUBLIC ${COMMON_SOURCES})
target_compile_definitions(${binary} 
    PRIVATE
    VERSION_MAJOR=${VERSION_MAJOR}
    VERSION_MINOR=${VERSION_MINOR}
    PIO_USB_USE_TINYUSB=${PIO_USE_TINYUSB}
    PIO_USB_DP_PIN_DEFAULT=${DP_PIN_DEFAULT}
    __disk_file_path__="${DISK_BIN}"
)

## Stack Hardening, RP2040-E5 GP15 Protection & Double-Reset BOOTSEL LED
## (4 KiB SCRATCH_X/SCRATCH_Y stacks + MPU guard; disable RP2040-E5 GP15 hijack so PIO-USB D- is never glitched)
add_definitions(
  -DPICO_USE_STACK_GUARDS=1
  -DPICO_STACK_SIZE=0x1000
  -DPICO_CORE1_STACK_SIZE=0x1000
  -DPICO_RP2040_USB_DEVICE_ENUMERATION_FIX=0
  -DPICO_BOOTSEL_VIA_DOUBLE_RESET_ACTIVITY_LED=25
)

## Support building a debug version
if (DH_DEBUG)
  add_definitions(
    -DDH_DEBUG
    -DPICO_QUEUE_MAX_LEVEL=1
  )
  list(APPEND COMMON_LINK_LIBRARIES hardware_adc)
endif()

if (DH_DEBUG_CDC_FLASH)
  if (NOT DH_DEBUG)
    message(FATAL_ERROR "DH_DEBUG_CDC_FLASH=ON requires DH_DEBUG=ON (USB CDC is disabled when DH_DEBUG=OFF)")
  endif()
  add_definitions(-DDH_DEBUG_CDC_FLASH)
endif()
  
target_include_directories(${binary} PUBLIC ${COMMON_INCLUDES})
target_link_libraries(${binary} PUBLIC ${COMMON_LINK_LIBRARIES})

## Configure Pico Library
pico_enable_stdio_usb(${binary} 0)
pico_enable_stdio_uart(${binary} 0)
pico_set_linker_script(${binary} ${CMAKE_SOURCE_DIR}/misc/memory_map.ld)

## Build other file formats as well
pico_add_extra_outputs(${binary})

# For internal firmware use, to simplify comparison: 0.72 -> 172
math(EXPR FIRMWARE_VERSION "${VERSION_MAJOR} * 1000 + ${VERSION_MINOR} + 100")

## Post-Build Commands
if (TARGET picotool)
  set(UF2_CONVERT_CMD $<TARGET_FILE:picotool> uf2 convert ${binary}.elf ${binary}.uf2 --family rp2040)
else()
  set(UF2_CONVERT_CMD ${CMAKE_BINARY_DIR}/elf2uf2/elf2uf2 ${binary}.elf ${binary}.uf2)
endif()

add_custom_command(
    TARGET ${binary} POST_BUILD
    COMMAND python3 ${CMAKE_SOURCE_DIR}/misc/crc32.py ${binary}.bin ${binary}.crc ${FIRMWARE_VERSION}
    COMMAND ${CMAKE_OBJCOPY} --update-section .section_metadata=${binary}.crc ${binary}.elf
    COMMAND ${CMAKE_OBJCOPY} -O binary ${binary}.elf ${binary}.bin
    COMMAND ${CMAKE_OBJCOPY} -O ihex ${binary}.elf ${binary}.hex
    COMMAND ${UF2_CONVERT_CMD}
    COMMENT "Update CRC32 section to match the actual binary"  
)

## Linker Options
target_link_options(${binary} PRIVATE
  -Xlinker
  --print-memory-usage
)

