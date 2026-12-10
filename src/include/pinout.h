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
#pragma once

/*==============================================================================
 *  Board Roles
 *==============================================================================*/

#define BOARD_ROLE (global_state.board_role)
#define OTHER_ROLE (BOARD_ROLE == OUTPUT_A ? OUTPUT_B : OUTPUT_A)

/*==============================================================================
 *  GPIO Pins (LED, USB)
 *==============================================================================*/

#define GPIO_LED_PIN   25 // LED is connected to pin 25 on a PICO
#ifndef PIO_USB_DP_PIN_DEFAULT
#define PIO_USB_DP_PIN_DEFAULT 14
#endif
#define PIO_USB_DP_PIN PIO_USB_DP_PIN_DEFAULT // D+ follows CMake DP_PIN_DEFAULT, D- is D+ + 1

/*==============================================================================
 *  Board Role Strap Pin (optional direct-wire fallback, no isolator)
 *==============================================================================*/

/* GP2 (Pin 4, adjacent to GND Pin 3): strap to GND on Board A, leave floating on Board B */
#define BOARD_ROLE_STRAP_PIN 2

/*==============================================================================
 *  Serial Pins (UART0 swapped to match user wiring: A=16/17, B=12/13)
 *==============================================================================*/

/* GP16 / GP17, Pins 21 (TX), 22 (RX) on Board A */
#define BOARD_A_TX 16
#define BOARD_A_RX 17

/* GP12 / GP13, Pins 16 (TX), 17 (RX) on Board B */
#define BOARD_B_TX 12
#define BOARD_B_RX 13

#define SERIAL_RX_PIN (global_state.board_role == OUTPUT_A ? BOARD_A_RX : BOARD_B_RX)
#define SERIAL_TX_PIN (global_state.board_role == OUTPUT_A ? BOARD_A_TX : BOARD_B_TX)
