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

#define _DH_STR_HELPER(x) #x
#define _DH_STR(x)        _DH_STR_HELPER(x)

bi_decl(bi_program_version_string("v" _DH_STR(VERSION_MAJOR) "." _DH_STR(VERSION_MINOR) "-directwire"));
bi_decl(bi_program_description("DeskHop dual-RP2040 USB KVM (direct-wire UART0, no isolator)"));
bi_decl(bi_program_feature("direct-wire UART0 3Mbaud A:GP16/17 B:GP12/13 GP2-strap"));
#ifdef DH_DEBUG
bi_decl(bi_program_feature("build: DH_DEBUG (USB CDC telemetry)"));
#else
bi_decl(bi_program_feature("build: release (no CDC)"));
#endif
bi_decl(bi_1pin_with_name(BOARD_ROLE_STRAP_PIN, "Role strap (GND=Board A, open=Board B)"));
bi_decl(bi_1pin_with_name(BOARD_A_TX, "UART0 TX (Board A)"));
bi_decl(bi_1pin_with_name(BOARD_A_RX, "UART0 RX (Board A)"));
bi_decl(bi_1pin_with_name(BOARD_B_TX, "UART0 TX (Board B)"));
bi_decl(bi_1pin_with_name(BOARD_B_RX, "UART0 RX (Board B)"));
bi_decl(bi_1pin_with_name(PIO_USB_DP_PIN, "PIO-USB Host D+"));
bi_decl(bi_1pin_with_name(PIO_USB_DP_PIN + 1, "PIO-USB Host D-"));
bi_decl(bi_1pin_with_name(GPIO_LED_PIN, "Status LED"));

/*********  Global Variables  **********/
device_t global_state     = {0};
device_t *device          = &global_state;
static volatile bool core1_lockout_ready = false;

firmware_metadata_t _firmware_metadata __attribute__((section(".section_metadata"))) = {
    .version = 0x0001,
};

/* ================================================== *
 * ==============  Main Program Loops  ============== *
 * ================================================== */

int main(void) {
    static task_t tasks_core0[] = {
        [0] = {.exec = &usb_device_task,          .frequency = _TOP()},      // .-> USB device task, needs to run as often as possible
        [1] = {.exec = &kick_watchdog_task,       .frequency = _HZ(30)},     // | Verify core1 is still running and if so, reset watchdog timer
        [2] = {.exec = &process_kbd_queue_task,   .frequency = _HZ(2000)},   // | Check if there were any keypresses and send them
        [3] = {.exec = &process_mouse_queue_task, .frequency = _HZ(2000)},   // | Check if there were any mouse movements and send them
        [4] = {.exec = &process_hid_queue_task,   .frequency = _HZ(1000)},   // | Check if there are any packets to send over vendor link
        [5] = {.exec = &process_uart_tx_task,     .frequency = _TOP()},      // | Check if there are any packets to send over UART
#ifdef DH_DEBUG
        [6] = {.exec = &diag_task,                .frequency = _HZ(200)},    // | Drain debug diagnostics over USB CDC
#endif
    };                                                                       // `----- then go back and repeat forever
    const int NUM_TASKS = ARRAY_SIZE(tasks_core0);

    // Wait for the board to settle
    sleep_ms(10);

    // Initial board setup
    initial_setup(device);

    // Initial state: default to Output A with output_epoch=0 so a freshly booted board
    // automatically adopts a running peer's active_output on first heartbeat if already switched.
    device->active_output = OUTPUT_A;
    device->output_epoch = 0;
    device->peer_host_online = true;
    restore_leds(device);

    // Start core 1 after hardware and shared state initialization is complete
    core1_lockout_ready = false;
    multicore_launch_core1(core1_main);

    // Enable multicore flash lockout on Core 0 and wait for Core 1 to register before starting tasks
    flash_safe_execute_core_init();
    while (!core1_lockout_ready) {
        tight_loop_contents();
    }

    // Setup the watchdog so we reboot and recover from a crash
    watchdog_enable(WATCHDOG_TIMEOUT, WATCHDOG_PAUSE_ON_DEBUG);

    while (true) {
        for (int i = 0; i < NUM_TASKS; i++)
            task_scheduler(device, &tasks_core0[i]);
    }
}

void core1_main() {
    static task_t tasks_core1[] = {
        [0] = {.exec = &usb_host_task,           .frequency = _TOP()},       // .-> USB host task, needs to run as often as possible
        [1] = {.exec = &packet_receiver_task,    .frequency = _TOP()},       // | Receive data over serial from the other board
        [2] = {.exec = &led_blinking_task,       .frequency = _HZ(30)},      // | Check if LED needs blinking
        [3] = {.exec = &led_sync_task,           .frequency = _HZ(30)},      // | Sync LED state if needed
        [4] = {.exec = &screensaver_task,        .frequency = _HZ(120)},     // | Handle "screensaver" movements
        [5] = {.exec = &firmware_upgrade_task,   .frequency = _HZ(4000)},    // | Send firmware to the other board if needed
        [6] = {.exec = &heartbeat_output_task,   .frequency = _HZ(1)},       // | Output periodic heartbeats
#ifdef DH_DEBUG
        [7] = {.exec = &diag_core1_poll,         .frequency = _HZ(100)},     // | Execute deferred CDC diagnostic commands on Core 1
#endif
    };                                                                       // `----- then go back and repeat forever
    const int NUM_TASKS = ARRAY_SIZE(tasks_core1);

    // Register Core 1 as a multicore flash lockout victim before entering the loop
    flash_safe_execute_core_init();
    __dmb();
    core1_lockout_ready = true;

    while (true) {
        // Update the timestamp, so core0 can figure out if we're dead
        device->core1_last_loop_pass = time_us_32();

        for (int i = 0; i < NUM_TASKS; i++)
            task_scheduler(device, &tasks_core1[i]);
    }
}
/* =======  End of Main Program Loops  ======= */
