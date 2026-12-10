/*
 * This file is part of DeskHop (https://github.com/hrvach/deskhop).
 * Multicore-safe USB CDC diagnostics for DH_DEBUG builds.
 */
#include "main.h"

#ifdef DH_DEBUG

#include <stdio.h>
#include <hardware/adc.h>
#include <hardware/sync.h>
#include <hardware/structs/padsbank0.h>
#include <hardware/structs/iobank0.h>
#include <hardware/regs/addressmap.h>
#include <hardware/regs/sysinfo.h>
#include "pio_usb_ll.h"

#define DIAG_QUEUE_LEN      48
#define DIAG_BOOT_RING_LEN  32
#define DIAG_LINE_MAX       224
#define DIAG_STATUS_PERIOD  2000000ULL /* 2 seconds */
#define DIAG_MOUSE_PERIOD   100000U    /* 100 ms (10 Hz) */
#define DIAG_TX_BREAK_MS    30         /* Non-blocking TX break duration */

typedef struct {
    char text[DIAG_LINE_MAX];
} diag_line_t;

static queue_t diag_queue;
static spin_lock_t *diag_lock = NULL;
static volatile bool diag_queue_ready = false;
static diag_line_t diag_boot_ring[DIAG_BOOT_RING_LEN];
static uint32_t diag_boot_cnt = 0;
static char diag_board_id[PICO_UNIQUE_BOARD_ID_SIZE_BYTES * 2 + 1] = {0};

static volatile bool diag_gp2_level = false;
static bool diag_wdt_reboot = false;
static bool diag_wdt_timeout = false;
static volatile uint32_t diag_uart_tx_pkts = 0;
static volatile uint32_t diag_uart_rx_pkts = 0;
static volatile uint32_t diag_uart_hb_rx = 0;
static volatile uint32_t diag_uart_bad_csum = 0;
static volatile uint32_t diag_kbd_local_cnt = 0;
static volatile uint32_t diag_kbd_uart_cnt = 0;
static volatile uint32_t diag_mse_local_cnt = 0;
static volatile uint32_t diag_mse_uart_cnt = 0;
static uint32_t diag_dropped = 0;
static volatile uint8_t diag_usbh_mask = 0;
static volatile uint16_t diag_last_vid = 0;
static volatile uint16_t diag_last_pid = 0;
static volatile bool diag_prev_dtr = false;

/* Core 0 <-> Core 1 TX DMA pause handshake for safe Core 1 UART probes */
static volatile bool diag_tx_pause_req = false;
static volatile bool diag_tx_paused_ack = false;
static bool diag_tx_break_active = false;
static absolute_time_t diag_tx_break_end;

/* Core 0 -> Core 1 deferred action flags (avoids Core 0 touching Core 1 HID/host state) */
static volatile bool diag_req_status = false;
static volatile bool diag_req_blink = false;
static uint32_t diag_req_toggle_cnt = 0;
static volatile bool diag_req_loopback = false;
static volatile bool diag_req_wireprobe = false;
static volatile bool diag_req_rxsample = false;
static volatile bool diag_req_txbreak = false;
static volatile bool diag_req_pinscan = false;
static volatile bool diag_req_hwinfo = false;

static uint64_t diag_last_status_us = 0;
static uint32_t diag_last_mse_local_us = 0;
static uint32_t diag_last_mse_uart_us = 0;
static uint8_t diag_last_mse_local_btn = 0;
static uint8_t diag_last_mse_uart_btn = 0;

static inline char role_char(uint8_t role) {
    return (role == OUTPUT_A) ? 'A' : 'B';
}

void diag_record_gp2(bool gp2_level) {
    diag_gp2_level = gp2_level;
}

void diag_init(device_t *state) {
    pico_get_unique_board_id_string(diag_board_id, sizeof(diag_board_id));
    diag_wdt_reboot = watchdog_caused_reboot();
    diag_wdt_timeout = watchdog_enable_caused_reboot();
    diag_lock = spin_lock_instance(spin_lock_claim_unused(true));
    queue_init(&diag_queue, sizeof(diag_line_t), DIAG_QUEUE_LEN);
    __dmb();
    diag_queue_ready = true;
    diag_log("BOOT ID=%s ROLE=%c(GP2=%u) CFG=%u WDT(caused=%u timeout=%u) FW=%u CRC=0x%08lx",
             diag_board_id,
             role_char(state->board_role),
             (unsigned)diag_gp2_level,
             (unsigned)state->config_mode_active,
             (unsigned)diag_wdt_reboot,
             (unsigned)diag_wdt_timeout,
             (unsigned)_firmware_metadata.version,
             (unsigned long)_firmware_metadata.checksum);
}

bool diag_uart_tx_pause_poll(bool dma_busy) {
    if (diag_tx_pause_req) {
        __dmb();
        diag_tx_paused_ack = !dma_busy;
        return true;
    }
    if (diag_tx_paused_ack)
        diag_tx_paused_ack = false;
    return false;
}

void diag_on_usb_disconnect(void) {
    diag_prev_dtr = false;
}

void diag_boot_blink(device_t *state) {
    /* Visual role signature at startup (runs BEFORE tud_init so USB enumeration isn't delayed):
       Board A = 1 long pulse (250 ms), Board B = 3 short pulses (80 ms). */
    if (state->board_role == OUTPUT_A) {
        gpio_put(GPIO_LED_PIN, 1);
        sleep_ms(250);
        gpio_put(GPIO_LED_PIN, 0);
        sleep_ms(150);
    } else {
        for (int i = 0; i < 3; i++) {
            gpio_put(GPIO_LED_PIN, 1);
            sleep_ms(80);
            gpio_put(GPIO_LED_PIN, 0);
            sleep_ms(80);
        }
    }
}

void diag_log(const char *fmt, ...) {
    if (!diag_queue_ready || diag_lock == NULL)
        return;

    diag_line_t line;
    uint32_t ms = to_ms_since_boot(get_absolute_time());
    int prefix = snprintf(line.text, sizeof(line.text), "[%lu.%03lu] ",
                          (unsigned long)(ms / 1000), (unsigned long)(ms % 1000));
    if (prefix < 0)
        prefix = 0;
    if (prefix >= (int)sizeof(line.text) - 3)
        prefix = (int)sizeof(line.text) - 3;

    va_list args;
    va_start(args, fmt);
    int n = vsnprintf(line.text + prefix, sizeof(line.text) - (size_t)prefix - 2, fmt, args);
    va_end(args);

    int total = prefix + (n > 0 ? n : 0);
    if (total > (int)sizeof(line.text) - 3)
        total = (int)sizeof(line.text) - 3;
    line.text[total++] = '\r';
    line.text[total++] = '\n';
    line.text[total] = '\0';

    /* Save first 32 non-keystroke, non-boilerplate boot/USB diagnostics under spinlock */
    const char *msg = line.text + prefix;
    bool skip_boot = (strncmp(msg, "KBD-", 4) == 0) ||
                     (strncmp(msg, "HOTKEY", 6) == 0) ||
                     (strncmp(msg, "SAMPLE ", 7) == 0) ||
                     (strncmp(msg, "TUSB: sizeof", 12) == 0) ||
                     (strncmp(msg, "TUSB:   ", 8) == 0) ||
                     (strncmp(msg, "TUSB: Chip", 10) == 0) ||
                     (strncmp(msg, "TUSB: HID init", 14) == 0) ||
                     (strncmp(msg, "TUSB: HUB init", 14) == 0);
    if (!skip_boot) {
        uint32_t irq = spin_lock_blocking(diag_lock);
        if (diag_boot_cnt < DIAG_BOOT_RING_LEN) {
            diag_boot_ring[diag_boot_cnt++] = line;
        }
        spin_unlock(diag_lock, irq);
    }

    if (!queue_try_add(&diag_queue, &line)) {
        uint32_t irq = spin_lock_blocking(diag_lock);
        diag_dropped++;
        spin_unlock(diag_lock, irq);
    }
}

void diag_print_status(device_t *state) {
    uint32_t dma_cnt = dma_channel_hw_addr(state->dma_rx_channel)->transfer_count;
    uint32_t uart_fr = uart_get_hw(SERIAL_UART)->fr;
    uint32_t uart_rsr = uart_get_hw(SERIAL_UART)->rsr;
    bool rx_lvl = gpio_get(SERIAL_RX_PIN);
    /* PIO-USB sets GPIO_OVERRIDE_INVERT on D+/D-, so invert back for physical voltage level */
    bool phys_dp = !gpio_get(PIO_USB_DP_PIN_DEFAULT);
    bool phys_dm = !gpio_get(PIO_USB_DP_PIN_DEFAULT + 1);
    root_port_t *root = PIO_USB_ROOT_PORT(0);
    uint32_t irq = spin_lock_blocking(diag_lock);
    uint32_t dropped = diag_dropped;
    spin_unlock(diag_lock, irq);

    diag_log("STATUS ID=%s ROLE=%c(GP2=%u pin=%u/%u) ACT=%c SC=%lu/%lu LED=%u(m=%u) KBD=%u MSE=%u USBH=0x%02x(%04x:%04x) UART(tx=%lu rx=%lu hb=%lu bad=%lu) EVT(kl=%lu ku=%lu ml=%lu mu=%lu) WDT=%u/%u DROP=%lu",
             diag_board_id,
             role_char(state->board_role),
             (unsigned)diag_gp2_level,
             (unsigned)SERIAL_TX_PIN,
             (unsigned)SERIAL_RX_PIN,
             role_char(state->active_output),
             (unsigned long)state->config.output[OUTPUT_A].screen_count,
             (unsigned long)state->config.output[OUTPUT_B].screen_count,
             (unsigned)state->onboard_led_state,
             (unsigned)state->config.led_mode,
             (unsigned)state->keyboard_connected,
             (unsigned)state->mouse_connected,
             (unsigned)diag_usbh_mask,
             (unsigned)diag_last_vid,
             (unsigned)diag_last_pid,
             (unsigned long)diag_uart_tx_pkts,
             (unsigned long)diag_uart_rx_pkts,
             (unsigned long)diag_uart_hb_rx,
             (unsigned long)diag_uart_bad_csum,
             (unsigned long)diag_kbd_local_cnt,
             (unsigned long)diag_kbd_uart_cnt,
             (unsigned long)diag_mse_local_cnt,
             (unsigned long)diag_mse_uart_cnt,
             (unsigned)diag_wdt_reboot,
             (unsigned)diag_wdt_timeout,
             (unsigned long)dropped);

    diag_log("HW GP(rx=%u dp=%u dm=%u all=0x%08lx) PIO(init=%u conn=%u fs=%u susp=%u ev=%u) UART0(fr=0x%02lx rsr=0x%lx) DMARX(cnt=%lu ptr=%lu) TUD=%u OS=%u/%u POS=%u/%u IDX=%lu/%lu REL=%u GM=%u SL=%u EP=%u PEER=%u",
             (unsigned)rx_lvl,
             (unsigned)phys_dp,
             (unsigned)phys_dm,
             (unsigned long)(sio_hw->gpio_in & 0x3fffffffu),
             (unsigned)root->initialized,
             (unsigned)root->connected,
             (unsigned)root->is_fullspeed,
             (unsigned)root->suspended,
             (unsigned)root->event,
             (unsigned long)uart_fr,
             (unsigned long)(uart_rsr & 0x0f),
             (unsigned long)dma_cnt,
             (unsigned long)state->dma_ptr,
             (unsigned)state->tud_connected,
             (unsigned)state->config.output[OUTPUT_A].os,
             (unsigned)state->config.output[OUTPUT_B].os,
             (unsigned)state->config.output[OUTPUT_A].pos,
             (unsigned)state->config.output[OUTPUT_B].pos,
             (unsigned long)state->config.output[OUTPUT_A].screen_index,
             (unsigned long)state->config.output[OUTPUT_B].screen_index,
             (unsigned)state->relative_mouse,
             (unsigned)state->gaming_mode,
             (unsigned)state->switch_lock,
             (unsigned)state->output_epoch,
             (unsigned)state->peer_host_online);
}

void diag_on_uart_tx(uint8_t type) {
    (void)type;
    diag_uart_tx_pkts++;
}

void diag_on_uart_rx(uint8_t type, bool checksum_ok) {
    if (!checksum_ok) {
        diag_uart_bad_csum++;
        return;
    }
    diag_uart_rx_pkts++;
    if (type == HEARTBEAT_MSG) {
        diag_uart_hb_rx++;
    } else if (type == FLASH_LED_MSG) {
        diag_log("UART-RX FLASH_LED");
    } else if (type == OUTPUT_SELECT_MSG) {
        diag_log("UART-RX OUTPUT_SELECT");
    }
}

void diag_on_kbd_local(uint8_t dev_idx, const hid_keyboard_report_t *report, bool to_host) {
    diag_kbd_local_cnt++;
    diag_log("KBD-LOCAL dev=%u mod=%02x keys=%02x,%02x,%02x,%02x,%02x,%02x -> %s",
             (unsigned)dev_idx,
             (unsigned)report->modifier,
             (unsigned)report->keycode[0], (unsigned)report->keycode[1],
             (unsigned)report->keycode[2], (unsigned)report->keycode[3],
             (unsigned)report->keycode[4], (unsigned)report->keycode[5],
             to_host ? "HOST" : "UART");
}

void diag_on_kbd_uart(const hid_keyboard_report_t *report) {
    diag_kbd_uart_cnt++;
    diag_log("KBD-UART mod=%02x keys=%02x,%02x,%02x -> HOST",
             (unsigned)report->modifier,
             (unsigned)report->keycode[0], (unsigned)report->keycode[1],
             (unsigned)report->keycode[2]);
}

void diag_on_hotkey(const hid_keyboard_report_t *report) {
    diag_log("HOTKEY mod=%02x k0=%02x k1=%02x",
             (unsigned)report->modifier,
             (unsigned)report->keycode[0],
             (unsigned)report->keycode[1]);
}

void diag_on_mouse_local(const mouse_values_t *values, const mouse_report_t *report, bool to_host) {
    diag_mse_local_cnt++;
    uint32_t now = time_us_32();
    bool important = (values->buttons != diag_last_mse_local_btn) || (values->wheel != 0) || (values->pan != 0);
    if (!important && (uint32_t)(now - diag_last_mse_local_us) < DIAG_MOUSE_PERIOD)
        return;

    diag_last_mse_local_us = now;
    diag_last_mse_local_btn = (uint8_t)values->buttons;
    diag_log("MSE-LOCAL dx=%ld dy=%ld btn=%02x whl=%ld abs=(%d,%d) -> %s",
             (long)values->move_x, (long)values->move_y,
             (unsigned)values->buttons, (long)values->wheel,
             (int)report->x, (int)report->y,
             to_host ? "HOST" : "UART");
}

void diag_on_mouse_uart(const mouse_report_t *report) {
    diag_mse_uart_cnt++;
    uint32_t now = time_us_32();
    bool important = (report->buttons != diag_last_mse_uart_btn) || (report->wheel != 0) || (report->pan != 0);
    if (!important && (uint32_t)(now - diag_last_mse_uart_us) < DIAG_MOUSE_PERIOD)
        return;

    diag_last_mse_uart_us = now;
    diag_last_mse_uart_btn = report->buttons;
    diag_log("MSE-UART abs=(%d,%d) btn=%02x whl=%d mode=%u -> HOST",
             (int)report->x, (int)report->y,
             (unsigned)report->buttons, (int)report->wheel,
             (unsigned)report->mode);
}

void diag_on_switch(uint8_t new_output, const char *source) {
    diag_log("SWITCH -> %c (%s)", role_char(new_output), source);
}

void diag_on_screen_count(uint8_t role, uint8_t count, const char *source) {
    diag_log("SCREEN-COUNT %c=%u (%s)", role_char(role), (unsigned)count, source);
}

void diag_on_hid_mount(uint8_t dev_addr, uint8_t instance, uint8_t proto, uint16_t desc_len,
                       bool has_kbd, bool has_mouse, bool uses_report_id) {
    diag_log("HID-MOUNT dev=%u itf=%u proto=%u desc=%uB kbd=%u mse=%u repid=%u",
             (unsigned)dev_addr, (unsigned)instance, (unsigned)proto,
             (unsigned)desc_len, (unsigned)has_kbd, (unsigned)has_mouse,
             (unsigned)uses_report_id);
}

void diag_on_hid_umount(uint8_t dev_addr, uint8_t instance, uint8_t proto) {
    diag_log("HID-UMOUNT dev=%u itf=%u proto=%u",
             (unsigned)dev_addr, (unsigned)instance, (unsigned)proto);
}

static bool diag_pause_uart_tx(void) {
    diag_tx_paused_ack = false;
    __dmb();
    diag_tx_pause_req = true;
    __dmb();
    absolute_time_t deadline = make_timeout_time_ms(10);
    while (!diag_tx_paused_ack && !time_reached(deadline)) {
        tight_loop_contents();
    }
    if (!diag_tx_paused_ack) {
        diag_tx_pause_req = false;
        __dmb();
        return false;
    }
    uart_tx_wait_blocking(SERIAL_UART);
    return true;
}

static void diag_resume_uart_tx(void) {
    __dmb();
    diag_tx_pause_req = false;
    __dmb();
}

static void diag_run_uart_loopback(device_t *state) {
    if (!diag_pause_uart_tx()) {
        diag_log("CMD: UART0 LBE loopback skipped (TX busy)");
        return;
    }

    uart_packet_t pkt = {.type = FLASH_LED_MSG};
    pkt.data[0] = ENABLE;
    uint8_t raw[RAW_PACKET_LENGTH];
    write_raw_packet(raw, &pkt);

    uint32_t before_rx = diag_uart_rx_pkts;
    hw_set_bits(&uart_get_hw(SERIAL_UART)->cr, UART_UARTCR_LBE_BITS);
    uart_write_blocking(SERIAL_UART, raw, RAW_PACKET_LENGTH);
    uart_tx_wait_blocking(SERIAL_UART);
    sleep_us(100);
    hw_clear_bits(&uart_get_hw(SERIAL_UART)->cr, UART_UARTCR_LBE_BITS);
    diag_resume_uart_tx();

    /* Let packet_receiver_task consume on Core 1 next loop; report DMA delta immediately */
    uint32_t dma_cnt = dma_channel_hw_addr(state->dma_rx_channel)->transfer_count;
    diag_log("CMD: UART0 LBE loopback sent 12B | rx_before=%lu dmarx_cnt=%lu",
             (unsigned long)before_rx, (unsigned long)dma_cnt);
}

static void diag_run_wire_probe(device_t *state) {
    (void)state;
    if (!diag_pause_uart_tx()) {
        diag_log("WIREPROBE skipped (TX busy)");
        return;
    }

    /* Non-destructive 50kOhm weak-pull 16-sample wire probe on TX/RX (TX DMA paused) */
    uint32_t rx_pad_saved = padsbank0_hw->io[SERIAL_RX_PIN];
    uint32_t tx_pad_saved = padsbank0_hw->io[SERIAL_TX_PIN];

    gpio_pull_down(SERIAL_RX_PIN);
    uint16_t rx_pd_mask = 0;
    for (int i = 0; i < 16; i++) {
        busy_wait_us(500);
        if (gpio_get(SERIAL_RX_PIN)) rx_pd_mask |= (uint16_t)(1u << i);
    }

    gpio_pull_up(SERIAL_RX_PIN);
    busy_wait_us(200);
    bool rx_pu = gpio_get(SERIAL_RX_PIN);
    padsbank0_hw->io[SERIAL_RX_PIN] = rx_pad_saved;

    /* Briefly release TX as input+pulldown to check if peer TX/external pullup is present */
    gpio_set_function(SERIAL_TX_PIN, GPIO_FUNC_SIO);
    gpio_set_dir(SERIAL_TX_PIN, GPIO_IN);
    gpio_pull_down(SERIAL_TX_PIN);
    uint16_t tx_pd_mask = 0;
    for (int i = 0; i < 16; i++) {
        busy_wait_us(500);
        if (gpio_get(SERIAL_TX_PIN)) tx_pd_mask |= (uint16_t)(1u << i);
    }
    padsbank0_hw->io[SERIAL_TX_PIN] = tx_pad_saved;
    gpio_set_function(SERIAL_TX_PIN, GPIO_FUNC_UART);
    diag_resume_uart_tx();

    diag_log("WIREPROBE tx(GP%u)_pd=0x%04x rx(GP%u)_pd=0x%04x rx_pu=%u pad=0x%02lx",
             (unsigned)SERIAL_TX_PIN, (unsigned)tx_pd_mask,
             (unsigned)SERIAL_RX_PIN, (unsigned)rx_pd_mask,
             (unsigned)rx_pu, (unsigned long)(rx_pad_saved & 0xff));
}

static void diag_run_rx_sample(device_t *state) {
    uint32_t mask_rx = 0;
    uint32_t edges = 0;
    bool prev = gpio_get(SERIAL_RX_PIN);
    for (int i = 0; i < 32; i++) {
        busy_wait_us(500);
        bool cur = gpio_get(SERIAL_RX_PIN);
        if (cur) mask_rx |= (1u << i);
        if (cur != prev) edges++;
        prev = cur;
    }
    uint32_t cur_ptr = (uint32_t)DMA_RX_BUFFER_SIZE - dma_channel_hw_addr(state->dma_rx_channel)->transfer_count;
    uint32_t start = (cur_ptr + DMA_RX_BUFFER_SIZE - 8) & (DMA_RX_BUFFER_SIZE - 1);
    uint8_t b[8];
    for (int i = 0; i < 8; i++)
        b[i] = uart_rxbuf[(start + (uint32_t)i) & (DMA_RX_BUFFER_SIZE - 1)];

    diag_log("SAMPLE TX(GP%u)_fn=%lu RX(GP%u)_fn=%lu rx32=0x%08lx(edges=%lu) RXTAIL=%02x %02x %02x %02x %02x %02x %02x %02x",
             (unsigned)SERIAL_TX_PIN,
             (unsigned long)(iobank0_hw->io[SERIAL_TX_PIN].ctrl & 0x1f),
             (unsigned)SERIAL_RX_PIN,
             (unsigned long)(iobank0_hw->io[SERIAL_RX_PIN].ctrl & 0x1f),
             (unsigned long)mask_rx, (unsigned long)edges,
             b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7]);
}

static void diag_start_tx_break(void) {
    if (diag_tx_break_active)
        return;
    if (!diag_pause_uart_tx()) {
        diag_log("CMD: GP%u TX break skipped (TX busy)", (unsigned)SERIAL_TX_PIN);
        return;
    }
    uart_set_break(SERIAL_UART, true);
    diag_tx_break_end = make_timeout_time_ms(DIAG_TX_BREAK_MS);
    diag_tx_break_active = true;
}

static void diag_poll_tx_break(void) {
    if (diag_tx_break_active && time_reached(diag_tx_break_end)) {
        uart_set_break(SERIAL_UART, false);
        diag_tx_break_active = false;
        diag_resume_uart_tx();
        diag_log("CMD: GP%u TX break %ums done", (unsigned)SERIAL_TX_PIN, (unsigned)DIAG_TX_BREAK_MS);
    }
}

static void diag_append_pin_list(char *dst, size_t dst_sz, uint32_t mask) {
    size_t pos = 0;
    dst[0] = '\0';
    for (uint pin = 0; pin <= 28; pin++) {
        if ((mask & (1u << pin)) == 0)
            continue;
        if (pos + 4 >= dst_sz)
            break;
        int n = snprintf(dst + pos, dst_sz - pos, "%s%u", pos ? "," : "", pin);
        if (n <= 0 || (size_t)n >= dst_sz - pos)
            break;
        pos += (size_t)n;
    }
    if (pos == 0)
        snprintf(dst, dst_sz, "none");
}

static void diag_run_pin_scan(device_t *state) {
    /* Safely probe spare GPIOs (0..22, 26..28) with 50kOhm weak pulls while leaving PIO-USB,
       power/internal pins (23..25), and active UART0 TX/RX (use 'w' for TX/RX) untouched. */
    uint32_t hi_mask = 0;
    uint32_t lo_mask = 0;
    uint32_t osc_mask = 0;

    for (uint pin = 0; pin <= 28; pin++) {
        if (pin == PIO_USB_DP_PIN_DEFAULT || pin == (PIO_USB_DP_PIN_DEFAULT + 1) ||
            pin == 23 || pin == 24 || pin == GPIO_LED_PIN ||
            pin == (uint)SERIAL_TX_PIN || pin == (uint)SERIAL_RX_PIN) {
            continue;
        }
        uint32_t pad_saved = padsbank0_hw->io[pin];
        uint32_t ctrl_saved = iobank0_hw->io[pin].ctrl;

        gpio_set_function(pin, GPIO_FUNC_SIO);
        gpio_set_dir(pin, GPIO_IN);
        gpio_pull_down(pin);
        busy_wait_us(200);
        bool pd = gpio_get(pin);

        gpio_pull_up(pin);
        busy_wait_us(200);
        bool pu = gpio_get(pin);

        padsbank0_hw->io[pin] = pad_saved;
        iobank0_hw->io[pin].ctrl = ctrl_saved;

        uint32_t bit = (1u << pin);
        if (pd && pu)
            hi_mask |= bit;
        else if (!pd && !pu)
            lo_mask |= bit;
        else if (pd && !pu)
            osc_mask |= bit;
    }

    char hi_buf[72], lo_buf[72], osc_buf[48];
    diag_append_pin_list(hi_buf, sizeof(hi_buf), hi_mask);
    diag_append_pin_list(lo_buf, sizeof(lo_buf), lo_mask);
    diag_append_pin_list(osc_buf, sizeof(osc_buf), osc_mask);
    diag_log("PINSCAN role=%c(uart=%u/%u skipped) H=[%s] L=[%s] OSC=[%s] hi=0x%08lx lo=0x%08lx",
             role_char(state->board_role), (unsigned)SERIAL_TX_PIN, (unsigned)SERIAL_RX_PIN,
             hi_buf, lo_buf, osc_buf,
             (unsigned long)hi_mask, (unsigned long)lo_mask);
}

static const char *jedec_vendor_name(uint8_t mfr) {
    switch (mfr) {
        case 0xEF: return "Winbond";
        case 0x68: return "BoyaMicro";
        case 0xC8: return "GigaDevice";
        case 0x85: return "Puya";
        case 0x5E: return "ZBit";
        case 0x20: return "XMC/Micron";
        case 0x9D: return "ISSI";
        case 0xC2: return "Macronix";
        case 0x1F: return "Adesto/Renesas";
        default:   return "Unknown";
    }
}

static char probe_gpio_state(uint pin) {
    uint32_t pad_saved = padsbank0_hw->io[pin];
    uint32_t ctrl_saved = iobank0_hw->io[pin].ctrl;

    gpio_set_function(pin, GPIO_FUNC_SIO);
    gpio_set_dir(pin, GPIO_IN);
    gpio_pull_down(pin);
    busy_wait_us(200);
    bool pd = gpio_get(pin);

    gpio_pull_up(pin);
    busy_wait_us(200);
    bool pu = gpio_get(pin);

    padsbank0_hw->io[pin] = pad_saved;
    iobank0_hw->io[pin].ctrl = ctrl_saved;

    if (pd && pu) return 'H';
    if (!pd && !pu) return 'L';
    if (!pd && pu) return 'F';
    return 'O';
}

static void diag_run_hwinfo(device_t *state) {
    uint32_t chip_id = *(const volatile uint32_t *)(SYSINFO_BASE + SYSINFO_CHIP_ID_OFFSET);
    uint32_t mfr_id = chip_id & 0xfffu;
    uint32_t part = (chip_id >> 12) & 0xffffu;
    uint32_t rev = (chip_id >> 28) & 0xfu;
    uint8_t chip_ver = rp2040_chip_version();
    uint8_t rom_ver = rp2040_rom_version();

    uint8_t jedec[3] = {0};
    bool jedec_ok = read_flash_jedec_id(jedec);
    uint32_t flash_kb = 0;
    if (jedec_ok && jedec[2] >= 0x10 && jedec[2] <= 0x1a)
        flash_kb = (1u << jedec[2]) / 1024u;

    char gp23 = probe_gpio_state(23);
    char gp24 = probe_gpio_state(24);
    char gp29 = probe_gpio_state(29);

    /* Sample GP29 (ADC3) voltage to detect VSYS/3 divider (~1650 mV on Official Pico vs floating on clones) */
    uint32_t pad29 = padsbank0_hw->io[29];
    uint32_t ctrl29 = iobank0_hw->io[29].ctrl;
    adc_init();
    adc_gpio_init(29);
    adc_select_input(3);
    busy_wait_us(100);
    (void)adc_read();
    uint32_t sum = 0;
    for (int i = 0; i < 4; i++)
        sum += adc_read();
    uint32_t adc3_raw = sum / 4u;
    uint32_t adc3_mv = (adc3_raw * 3300u) / 4095u;
    padsbank0_hw->io[29] = pad29;
    iobank0_hw->io[29].ctrl = ctrl29;

    const char *guess = "UNKNOWN_CLONE";
    if (gp24 == 'H' && adc3_mv >= 1100 && adc3_mv <= 2100) {
        if (flash_kb == 2048u)
            guess = (jedec[0] == 0xEF) ? "OFFICIAL_PICO_2MB" : "RP2040_CLONE_2MB_VBUS";
        else
            guess = "WAVESHARE_PLUS_OR_VBUS_CLONE";
    } else if (gp24 == 'F' && gp29 == 'F') {
        guess = (flash_kb >= 4096u) ? "YD-RP2040_OR_WEACT_CLONE" : "RP2040_CLONE_NO_VBUS_DIV";
    }

    diag_log("HWINFO ID=%s ROLE=%c CHIP=0x%08lx(mfr=0x%03lx part=0x%04lx rev=%lu) VER=B%u ROM=v%u",
             diag_board_id, role_char(state->board_role),
             (unsigned long)chip_id, (unsigned long)mfr_id, (unsigned long)part, (unsigned long)rev,
             (unsigned)chip_ver, (unsigned)rom_ver);
    diag_log("HWFLASH ok=%u JEDEC=%02x:%02x:%02x(%s) SIZE=%luKB(%luMB) GP23=%c GP24=%c GP29=%c ADC3=%lumV(%lu) GUESS=%s",
             (unsigned)jedec_ok,
             (unsigned)jedec[0], (unsigned)jedec[1], (unsigned)jedec[2],
             jedec_vendor_name(jedec[0]),
             (unsigned long)flash_kb, (unsigned long)(flash_kb / 1024u),
             gp23, gp24, gp29,
             (unsigned long)adc3_mv, (unsigned long)adc3_raw,
             guess);
}

/* Core 1 poll: safely executes CDC-requested blink/toggle/loopback/probe actions on Core 1 */
void diag_core1_poll(device_t *state) {
    diag_poll_tx_break();

    if (diag_req_blink) {
        diag_req_blink = false;
        diag_log("CMD: blink local + send FLASH_LED over UART");
        blink_led(state);
        send_value(ENABLE, FLASH_LED_MSG);
    }
    uint32_t toggles = 0;
    if (diag_lock != NULL) {
        uint32_t irq = spin_lock_blocking(diag_lock);
        toggles = diag_req_toggle_cnt;
        diag_req_toggle_cnt = 0;
        spin_unlock(diag_lock, irq);
    }
    for (uint32_t i = 0; i < toggles; i++) {
        uint8_t next = state->active_output ^ 1;
        diag_log("CMD: toggle active output -> %c", role_char(next));
        set_active_output(state, next);
    }
    if (!diag_tx_break_active) {
        if (diag_req_loopback) {
            diag_req_loopback = false;
            diag_run_uart_loopback(state);
        }
        if (diag_req_wireprobe) {
            diag_req_wireprobe = false;
            diag_run_wire_probe(state);
        }
        if (diag_req_txbreak) {
            diag_req_txbreak = false;
            diag_start_tx_break();
        }
    }
    if (diag_req_rxsample) {
        diag_req_rxsample = false;
        diag_run_rx_sample(state);
    }
    if (diag_req_pinscan) {
        diag_req_pinscan = false;
        diag_run_pin_scan(state);
    }
    if (diag_req_hwinfo) {
        diag_req_hwinfo = false;
        diag_run_hwinfo(state);
    }
}

/* Core 0 task: drains diag_queue to USB CDC and prints periodic/requested status */
void diag_task(device_t *state) {
    if (!diag_queue_ready)
        return;

    diag_line_t line;
    if (!tud_cdc_connected()) {
        /* Clear DTR tracking across USB bus resets (which bypass tud_umount_cb) and discard stale lines */
        diag_prev_dtr = false;
        while (queue_try_remove(&diag_queue, &line)) {
        }
        return;
    }

    uint64_t now = time_us_64();
    if (diag_req_status || (now - diag_last_status_us >= DIAG_STATUS_PERIOD)) {
        diag_req_status = false;
        diag_last_status_us = now;
        diag_print_status(state);
    }

    int sent = 0;
    while (sent < 16 && queue_try_peek(&diag_queue, &line)) {
        uint32_t len = (uint32_t)strlen(line.text);
        if (tud_cdc_write_available() < len) {
            tud_cdc_write_flush();
            break;
        }
        tud_cdc_write(line.text, len);
        queue_try_remove(&diag_queue, &line);
        sent++;
    }
    if (sent > 0) {
        tud_cdc_write_flush();
    }
}

/* TinyUSB Host callbacks (Core 1) for raw USB attach/detach visibility */
void tuh_mount_cb(uint8_t daddr) {
    uint16_t vid = 0, pid = 0;
    tuh_vid_pid_get(daddr, &vid, &pid);
    if (daddr < 8)
        diag_usbh_mask |= (uint8_t)(1u << daddr);
    diag_last_vid = vid;
    diag_last_pid = pid;
    diag_log("USBH-MOUNT dev=%u vid=%04x pid=%04x", (unsigned)daddr, (unsigned)vid, (unsigned)pid);
    blink_led(&global_state);
}

void tuh_umount_cb(uint8_t daddr) {
    if (daddr < 8)
        diag_usbh_mask &= (uint8_t)~(1u << daddr);
    diag_log("USBH-UMOUNT dev=%u", (unsigned)daddr);
}

/* TinyUSB Device CDC callbacks (Core 0) */
void tud_cdc_line_state_cb(uint8_t itf, bool dtr, bool rts) {
    (void)itf;
    (void)rts;
    if (dtr && !diag_prev_dtr) {
#ifdef DH_DEBUG_CDC_FLASH
        diag_log("=== DeskHop Diag v%d.%02d | cmds: s=status h=hwinfo b=blink+uart t=toggle l=loopback w=wireprobe p=sample k=break x=pinscan flash=bootsel ===",
                 VERSION_MAJOR, VERSION_MINOR);
#else
        diag_log("=== DeskHop Diag v%d.%02d | cmds: s=status h=hwinfo b=blink+uart t=toggle l=loopback w=wireprobe p=sample k=break x=pinscan ===",
                 VERSION_MAJOR, VERSION_MINOR);
#endif
        uint32_t irq = spin_lock_blocking(diag_lock);
        uint32_t count = diag_boot_cnt;
        spin_unlock(diag_lock, irq);
        if (count > DIAG_BOOT_RING_LEN)
            count = DIAG_BOOT_RING_LEN;
        for (uint32_t i = 0; i < count; i++) {
            diag_line_t snap;
            irq = spin_lock_blocking(diag_lock);
            snap = diag_boot_ring[i];
            spin_unlock(diag_lock, irq);
            queue_try_add(&diag_queue, &snap);
        }
        diag_req_status = true;
    }
    diag_prev_dtr = dtr;
}

void tud_cdc_rx_cb(uint8_t itf) {
    char buf[64];
    /* Drain entire RX FIFO in full 64-byte chunks so TinyUSB always rearms EP OUT */
    while (tud_cdc_n_available(itf) > 0) {
        uint32_t count = tud_cdc_n_read(itf, buf, sizeof(buf));
        if (count == 0)
            break;

        if (count >= 5 && memcmp(buf, "flash", 5) == 0) {
#ifdef DH_DEBUG_CDC_FLASH
            reset_usb_boot(1 << PICO_DEFAULT_LED_PIN, 0);
#endif
            return;
        }

        for (uint32_t i = 0; i < count; i++) {
            switch (buf[i]) {
                case 's':
                case 'S':
                case '?':
                    diag_req_status = true;
                    break;
                case 'b':
                case 'B':
                    diag_req_blink = true;
                    break;
                case 't':
                case 'T':
                    if (diag_lock != NULL) {
                        uint32_t irq = spin_lock_blocking(diag_lock);
                        diag_req_toggle_cnt++;
                        spin_unlock(diag_lock, irq);
                    }
                    break;
                case 'l':
                case 'L':
                    diag_req_loopback = true;
                    break;
                case 'w':
                case 'W':
                    diag_req_wireprobe = true;
                    break;
                case 'p':
                case 'P':
                    diag_req_rxsample = true;
                    break;
                case 'k':
                case 'K':
                    diag_req_txbreak = true;
                    break;
                case 'x':
                case 'X':
                    diag_req_pinscan = true;
                    break;
                case 'h':
                case 'H':
                    diag_req_hwinfo = true;
                    break;
                default:
                    break;
            }
        }
    }
}

#endif
