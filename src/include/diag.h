/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 * Diagnostics module for DH_DEBUG builds (multicore-safe USB CDC telemetry).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "structs.h"

#ifdef DH_DEBUG

void diag_init(device_t *state);
void diag_record_gp2(bool gp2_level);
void diag_boot_blink(device_t *state);
void diag_task(device_t *state);
void diag_core1_poll(device_t *state);
bool diag_uart_tx_pause_poll(bool dma_busy);
void diag_on_usb_disconnect(void);
void diag_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void diag_print_status(device_t *state);

void diag_on_uart_tx(uint8_t type);
void diag_on_uart_rx(uint8_t type, bool checksum_ok);
void diag_on_kbd_local(uint8_t dev_idx, const hid_keyboard_report_t *report, bool to_host);
void diag_on_kbd_uart(const hid_keyboard_report_t *report);
void diag_on_hotkey(const hid_keyboard_report_t *report);
void diag_on_mouse_local(const mouse_values_t *values, const mouse_report_t *report, bool to_host);
void diag_on_mouse_uart(const mouse_report_t *report);
void diag_on_switch(uint8_t new_output, const char *source);
void diag_on_screen_count(uint8_t role, uint8_t count, const char *source);
void diag_on_hid_mount(uint8_t dev_addr, uint8_t instance, uint8_t proto, uint16_t desc_len,
                       bool has_kbd, bool has_mouse, bool uses_report_id);
void diag_on_hid_umount(uint8_t dev_addr, uint8_t instance, uint8_t proto);

#else

static inline void diag_init(device_t *state) { (void)state; }
static inline void diag_record_gp2(bool gp2_level) { (void)gp2_level; }
static inline void diag_boot_blink(device_t *state) { (void)state; }
static inline void diag_task(device_t *state) { (void)state; }
static inline void diag_core1_poll(device_t *state) { (void)state; }
static inline bool diag_uart_tx_pause_poll(bool dma_busy) { (void)dma_busy; return false; }
static inline void diag_on_usb_disconnect(void) {}
static inline void diag_log(const char *fmt, ...) { (void)fmt; }
static inline void diag_print_status(device_t *state) { (void)state; }

static inline void diag_on_uart_tx(uint8_t type) { (void)type; }
static inline void diag_on_uart_rx(uint8_t type, bool checksum_ok) { (void)type; (void)checksum_ok; }
static inline void diag_on_kbd_local(uint8_t dev_idx, const hid_keyboard_report_t *report, bool to_host) {
    (void)dev_idx; (void)report; (void)to_host;
}
static inline void diag_on_kbd_uart(const hid_keyboard_report_t *report) { (void)report; }
static inline void diag_on_hotkey(const hid_keyboard_report_t *report) { (void)report; }
static inline void diag_on_mouse_local(const mouse_values_t *values, const mouse_report_t *report, bool to_host) {
    (void)values; (void)report; (void)to_host;
}
static inline void diag_on_mouse_uart(const mouse_report_t *report) { (void)report; }
static inline void diag_on_switch(uint8_t new_output, const char *source) { (void)new_output; (void)source; }
static inline void diag_on_screen_count(uint8_t role, uint8_t count, const char *source) {
    (void)role; (void)count; (void)source;
}
static inline void diag_on_hid_mount(uint8_t dev_addr, uint8_t instance, uint8_t proto, uint16_t desc_len,
                                     bool has_kbd, bool has_mouse, bool uses_report_id) {
    (void)dev_addr; (void)instance; (void)proto; (void)desc_len;
    (void)has_kbd; (void)has_mouse; (void)uses_report_id;
}
static inline void diag_on_hid_umount(uint8_t dev_addr, uint8_t instance, uint8_t proto) {
    (void)dev_addr; (void)instance; (void)proto;
}

#endif
