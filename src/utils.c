/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 * Copyright (c) 2025 Hrvoje Cavrak
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3.
 *
 * See the file LICENSE for the full license text.
 */

#include "main.h"

/* ================================================== *
 * ==============  Checksum Functions  ============== *
 * ================================================== */

uint8_t calc_checksum(const uint8_t *data, int length) {
    uint8_t checksum = 0;

    for (int i = 0; i < length; i++) {
        checksum ^= data[i];
    }

    return checksum;
}

bool verify_checksum(const uart_packet_t *packet) {
    uint8_t checksum = calc_checksum(packet->data, PACKET_DATA_LENGTH);
    return checksum == packet->checksum;
}

uint32_t crc32_iter(uint32_t crc, const uint8_t byte) {
    crc ^= byte;
    crc = (crc >> 4) ^ crc32_nibble_table[crc & 0x0fu];
    crc = (crc >> 4) ^ crc32_nibble_table[crc & 0x0fu];
    return crc;
}

/* TODO - use DMA sniffer's built-in CRC32 */
uint32_t calc_crc32(const uint8_t *s, size_t n) {
    uint32_t crc = 0xffffffff;

    for(size_t i=0; i < n; i++) {
        crc = crc32_iter(crc, s[i]);
    }

    return ~crc;
}

uint32_t calculate_firmware_crc32(void) {
    return calc_crc32(ADDR_FW_RUNNING, STAGING_IMAGE_SIZE - FLASH_SECTOR_SIZE);
}

bool commit_staged_firmware(device_t *state, uint32_t expected_crc) {
    static uint8_t commit_page[FLASH_PAGE_SIZE];
    const firmware_metadata_t *staged_meta =
        (const firmware_metadata_t *)(ADDR_FW_STAGING + (STAGING_IMAGE_SIZE - FLASH_SECTOR_SIZE));
    uint32_t staged_crc = calc_crc32(ADDR_FW_STAGING, STAGING_IMAGE_SIZE - FLASH_SECTOR_SIZE);

    if (staged_crc != expected_crc ||
        staged_meta->magic != FIRMWARE_METADATA_MAGIC ||
        staged_meta->checksum != staged_crc) {
        return false;
    }

    for (uint32_t off = 0; off < STAGING_IMAGE_SIZE; off += FLASH_PAGE_SIZE) {
        memcpy(commit_page, ADDR_FW_STAGING + off, FLASH_PAGE_SIZE);
        write_flash_page((uint32_t)ADDR_FW_RUNNING + off - XIP_BASE, commit_page);
        if ((off & 0xfffu) == 0u)
            toggle_led();
    }

    if (calculate_firmware_crc32() != staged_crc) {
        erase_flash_sector((uint32_t)ADDR_FW_RUNNING - XIP_BASE);
        reset_usb_boot(1 << PICO_DEFAULT_LED_PIN, 0);
    }

    state->_running_fw = _firmware_metadata;
    state->reboot_requested = true;
    return true;
}

/* ================================================== *
 * Flash and config functions
 * ================================================== */

#define FLASH_LOCKOUT_TIMEOUT_MS 200u

auto_init_mutex(flash_op_mutex);

typedef struct {
    uint32_t target_addr;
    const uint8_t *buffer;
    bool erase_sector;
    bool program_page;
} flash_op_ctx_t;

static void __no_inline_not_in_flash_func(flash_op_callback)(void *param) {
    const flash_op_ctx_t *ctx = (const flash_op_ctx_t *)param;
    if (ctx->erase_sector)
        flash_range_erase(ctx->target_addr, FLASH_SECTOR_SIZE);
    if (ctx->program_page)
        flash_range_program(ctx->target_addr, ctx->buffer, FLASH_PAGE_SIZE);
}

static void run_flash_op(const flash_op_ctx_t *ctx) {
    mutex_enter_blocking(&flash_op_mutex);
    watchdog_update();
    int rc = flash_safe_execute(flash_op_callback, (void *)ctx, FLASH_LOCKOUT_TIMEOUT_MS);
    if (rc == PICO_ERROR_TIMEOUT) {
        watchdog_update();
        rc = flash_safe_execute(flash_op_callback, (void *)ctx, FLASH_LOCKOUT_TIMEOUT_MS);
    }
    watchdog_update();
    mutex_exit(&flash_op_mutex);
    if (get_core_num() == 1)
        global_state.core1_last_loop_pass = time_us_32();
    (void)rc;
}

void erase_flash_sector(uint32_t target_addr) {
    const flash_op_ctx_t ctx = {
        .target_addr = target_addr,
        .buffer = NULL,
        .erase_sector = true,
        .program_page = false,
    };
    run_flash_op(&ctx);
}

void wipe_config(void) {
    erase_flash_sector((uint32_t)ADDR_CONFIG - XIP_BASE);
}

#ifdef DH_DEBUG
typedef struct {
    uint8_t rx[4];
} flash_jedec_ctx_t;

static void __no_inline_not_in_flash_func(flash_jedec_callback)(void *param) {
    static const uint8_t tx[4] = {0x9F, 0x00, 0x00, 0x00};
    flash_jedec_ctx_t *ctx = (flash_jedec_ctx_t *)param;
    flash_do_cmd(tx, ctx->rx, sizeof(tx));
}

bool read_flash_jedec_id(uint8_t out[3]) {
    flash_jedec_ctx_t ctx = {0};
    mutex_enter_blocking(&flash_op_mutex);
    int rc = flash_safe_execute(flash_jedec_callback, &ctx, FLASH_LOCKOUT_TIMEOUT_MS);
    mutex_exit(&flash_op_mutex);
    if (rc != PICO_OK)
        return false;
    out[0] = ctx.rx[1];
    out[1] = ctx.rx[2];
    out[2] = ctx.rx[3];
    return true;
}
#endif

void program_flash_page(uint32_t target_addr, uint8_t *buffer) {
    /* Program a single 256-byte page assuming its 4 KB sector was already erased */
    const flash_op_ctx_t ctx = {
        .target_addr = target_addr,
        .buffer = buffer,
        .erase_sector = false,
        .program_page = true,
    };
    run_flash_op(&ctx);
}

void write_flash_page(uint32_t target_addr, uint8_t *buffer) {
    /* Start of sector == first 256-byte page in a 4096 byte block */
    const flash_op_ctx_t ctx = {
        .target_addr = target_addr,
        .buffer = buffer,
        .erase_sector = ((target_addr & 0xf00) == 0),
        .program_page = true,
    };
    run_flash_op(&ctx);
}

void load_config(device_t *state) {
    const config_t *config   = ADDR_CONFIG;
    config_t *running_config = &state->config;

    /* Load the flash config first, including the checksum */
    memcpy(running_config, config, sizeof(config_t));

    /* Calculate and update checksum, size without checksum */
    uint32_t checksum = calc_crc32((uint8_t *)running_config, offsetof(config_t, checksum));

    /* We expect a certain byte to start the config header */
    bool magic_header_fail = (running_config->magic_header != 0xB00B1E5);

    /* We expect the checksum to match */
    bool checksum_fail = (running_config->checksum != checksum);

    /* We expect the config version to match exactly, to avoid erroneous values */
    bool version_fail = (running_config->version != CURRENT_CONFIG_VERSION);

    /* On any condition failing, we fall back to default config */
    if (magic_header_fail || checksum_fail || version_fail)
        memcpy(running_config, &default_config, sizeof(config_t));
}

void save_config(device_t *state) {
    _Static_assert(sizeof(config_t) <= FLASH_PAGE_SIZE, "config_t must fit in one flash page");
    uint8_t config_page[FLASH_PAGE_SIZE];
    uint8_t *raw_config = (uint8_t *)&state->config;

    /* Calculate and update checksum, size without checksum */
    uint32_t checksum      = calc_crc32(raw_config, offsetof(config_t, checksum));
    state->config.checksum = checksum;

    /* Copy the config to a dedicated page buffer (decoupled from state->page_buffer) */
    memcpy(config_page, raw_config, sizeof(config_t));
    memset(config_page + sizeof(config_t), 0, FLASH_PAGE_SIZE - sizeof(config_t));

    /* Write the new config to flash */
    write_flash_page((uint32_t)ADDR_CONFIG - XIP_BASE, config_page);
}

void reset_config_timer(device_t *state) {
    /* Once this is reached, we leave the config mode */
    state->config_mode_timer = time_us_64() + CONFIG_MODE_TIMEOUT;
}

void _configure_flash_cs(enum gpio_override gpo, uint pin_index) {
  hw_write_masked(&ioqspi_hw->io[pin_index].ctrl,
                  gpo << IO_QSPI_GPIO_QSPI_SS_CTRL_OEOVER_LSB,
                  IO_QSPI_GPIO_QSPI_SS_CTRL_OEOVER_BITS);
}

bool is_bootsel_pressed(void) {
  const uint CS_PIN_INDEX = 1;
  uint32_t flags = save_and_disable_interrupts();

  /* Set chip select to high impedance */
  _configure_flash_cs(GPIO_OVERRIDE_LOW, CS_PIN_INDEX);
  sleep_us(20);

  /* Button pressed pulls pin DOWN, so invert */
  bool button_pressed = !(sio_hw->gpio_hi_in & (1u << CS_PIN_INDEX));

  /* Restore chip select state */
  _configure_flash_cs(GPIO_OVERRIDE_NORMAL, CS_PIN_INDEX);
  restore_interrupts(flags);

  return button_pressed;
}

void request_byte(device_t *state, uint32_t address) {
    uart_packet_t packet = {
        .data32[0] = address,
        .type = REQUEST_BYTE_MSG,
    };
    state->fw.byte_done = false;
    state->fw.last_req_us = time_us_32();

    queue_try_add(&global_state.uart_tx_queue, &packet);
}

void reboot(void) {
    *((volatile uint32_t*)(PPB_BASE + 0x0ED0C)) = 0x5FA0004;
}

bool is_start_of_packet(device_t *state) {
    return (uart_rxbuf[state->dma_ptr] == START1 && uart_rxbuf[NEXT_RING_IDX(state->dma_ptr)] == START2);
}

uint32_t get_ptr_delta(uint32_t current_pointer, device_t *state) {
    uint32_t delta;

    if (current_pointer >= state->dma_ptr)
        delta = current_pointer - state->dma_ptr;
    else
        delta = DMA_RX_BUFFER_SIZE - state->dma_ptr + current_pointer;

    /* Clamp to 12 bits since it can never be bigger */
    delta = delta & 0x3FF;

    return delta;
}

void fetch_packet(device_t *state) {
    uint8_t *dst = (uint8_t *)&state->in_packet;

    for (int i = 0; i < RAW_PACKET_LENGTH; i++) {
        /* Skip the header preamble */
        if (i >= START_LENGTH)
            dst[i - START_LENGTH] = uart_rxbuf[state->dma_ptr];

        state->dma_ptr = NEXT_RING_IDX(state->dma_ptr);
    }
}

/* Validating any input is mandatory. Only packets of these type are allowed
   to be sent to the device over configuration endpoint. */
bool validate_packet(uart_packet_t *packet) {
    const enum packet_type_e ALLOWED_PACKETS[] = {
        FLASH_LED_MSG,
        GET_VAL_MSG,
        GET_ALL_VALS_MSG,
        SET_VAL_MSG,
        WIPE_CONFIG_MSG,
        SAVE_CONFIG_MSG,
        REBOOT_MSG,
        PROXY_PACKET_MSG,
    };
    uint8_t packet_type = packet->type;

    /* Proxied packets are encapsulated in the data field, but same rules apply */
    if (packet->type == PROXY_PACKET_MSG)
        packet_type = packet->data[0];

    for (int i = 0; i < ARRAY_SIZE(ALLOWED_PACKETS); i++) {
        if (ALLOWED_PACKETS[i] == packet_type)
            return true;
    }
    return false;
}


/* ================================================== *
 * Debug functions
 * ================================================== */
#ifdef DH_DEBUG

static bool is_noisy_hid_poll_log(const char *s, bool *suppress_next_ok) {
    if (strcmp(s, "HID xfer callback") == 0 ||
        strncmp(s, "  Get Report callback (", 23) == 0)
        return true;
    if ((strncmp(s, "  Queue EP ", 11) == 0 && s[11] == '8' && s[12] != '0') ||
        (strncmp(s, "Claimed EP 0x", 13) == 0 && s[13] == '8' && s[14] != '0') ||
        (s[0] == '[' && s[1] != '\0' && s[2] == ']' &&
         strncmp(s + 3, " Claimed EP 0x", 14) == 0 && s[17] == '8' && s[18] != '0')) {
        *suppress_next_ok = (s[0] == ' ');
        return true;
    }
    if (strncmp(s, "on EP ", 6) == 0 && s[6] == '8' && s[7] != '0')
        return true;
    if (*suppress_next_ok) {
        *suppress_next_ok = false;
        if (strcmp(s, "OK") == 0)
            return true;
    }
    return false;
}

int dh_debug_printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    char buffer[160];

    int string_len = vsnprintf(buffer, sizeof(buffer), format, args);
    va_end(args);

    int end = (string_len > 0) ? ((string_len < (int)sizeof(buffer)) ? string_len : (int)sizeof(buffer) - 1) : 0;
    if (end == 0)
        return string_len;

    if (get_core_num() == 1) {
        /* TinyUSB host prints byte-by-byte via tu_printf; coalesce Core 1 output into full lines */
        static char line_buf[160];
        static uint16_t line_len = 0;
        static bool suppress_next_ok = false;

        for (int i = 0; i < end; i++) {
            char c = buffer[i];
            if (c == '\r')
                continue;
            if (c == '\n') {
                if (line_len > 0) {
                    line_buf[line_len] = '\0';
                    if (!is_noisy_hid_poll_log(line_buf, &suppress_next_ok))
                        diag_log("TUSB: %s", line_buf);
                    line_len = 0;
                }
            } else {
                if (line_len >= sizeof(line_buf) - 1) {
                    line_buf[line_len] = '\0';
                    if (!is_noisy_hid_poll_log(line_buf, &suppress_next_ok))
                        diag_log("TUSB: %s", line_buf);
                    line_len = 0;
                }
                line_buf[line_len++] = c;
            }
        }
        return string_len;
    }

    while (end > 0 && (buffer[end - 1] == '\n' || buffer[end - 1] == '\r'))
        buffer[--end] = '\0';

    if (end > 0)
        diag_log("TUSB: %s", buffer);

    return string_len;
}
#else

int dh_debug_printf(const char *format, ...) {
    return 0;
}

#endif
