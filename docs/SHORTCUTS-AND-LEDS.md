# DeskHop Keyboard Shortcuts & LED Behavior Reference

Verified directly against this fork's `main` firmware (**`v0.81-directwire`**, `src/keyboard.c`, `src/handlers.c`, `src/led.c`, `src/tasks.c`, `src/usb.c`, `src/mouse.c`, `src/setup.c`, `src/utils.c`, `src/ramdisk.c`, `src/diag.c`, `src/include/constants.h`, `src/include/user_config.h`, `src/defaults.c`).

**Related Docs:** [README](../README.md) · [Getting Started & Wiring Guide](GETTING-STARTED.md)

---

## 1. Keyboard Shortcuts

All hotkeys are evaluated on **Board A** (or whichever board has the keyboard attached) in `process_keyboard_report()` (`src/keyboard.c`).

| Shortcut | Action | Sent to OS? | Blink Ack? | Notes |
| --- | --- | --- | --- | --- |
| **`Left Ctrl` + `Caps Lock`** | **Switch active PC** (`A` ↔ `B`) | No | No | Switches immediately, updates active board LED & QMK/Keychron VIA RGB (**Cyan-Blue** `A` ↔ **Emerald Green** `B`), and calls `release_all_keys()` on both boards. Blocked when **Switch Lock** is ON (not blocked by Gaming Mode). |
| **`Right Ctrl` + `Right Alt`** | **Toggle Mouse Zoom** (slow/precision pointer) | **Yes** | Yes | Divides mouse movement speed by 4 (`MOUSE_ZOOM_SCALING_FACTOR = 2`, bit-shift `speed >> 2` in `src/mouse.c`) for fine cursor control; synced over UART to both boards. |
| **`Right Ctrl` + `K`** | **Toggle Switch Lock** | No | Yes | Locks both mouse edge-switching and `Left Ctrl + Caps Lock` switching to the current PC. Sets QMK/Keychron VIA RGB to **Purple/Magenta**. |
| **`Right Ctrl` + `L`** | **Lock Both PCs** simultaneously | No* | Yes | Sends OS lock shortcut to **both** PCs (`Win + L` for Windows/Linux, `Ctrl + Cmd + Q` for macOS). This fork defaults both outputs to `WINDOWS` (`Win + L`). |
| **`Left Ctrl` + `Right Shift` + `G`** | **Toggle Gaming Mode** | No | Yes | Switches mouse to pure **Relative** HID passthrough and disables mouse edge-switching. Sets QMK/Keychron VIA RGB to **Red**. Can also be enabled as the boot default via WebHID (`config.gaming_mode_default`). Useful for games, VMs, or testing multi-monitor reach on Windows. |
| **`Left Ctrl` + `Right Shift` + `S`** | **Enable Pong Screensaver** (active PC) | No | Yes | Bounces the cursor across the active PC's screen after `idle_time_us` (default 240 s). |
| **`Left Ctrl` + `Right Shift` + `J`** | **Enable Jitter Screensaver** (active PC) | No | Yes | Nudges the cursor subtly every 10 s after `idle_time_us` (default 240 s). |
| **`Left Ctrl` + `Right Shift` + `X`** | **Disable Screensaver** (active PC) | No | Yes | Turns off Pong/Jitter screensaver on the currently active output. |
| **`Right Shift` + `F12` + `D`** | **Wipe Flash Config** (both boards) | No | Yes | Erases `FLASH_CONFIG` (`0x101FF000`) on **both** boards and reloads compile-time defaults (`WINDOWS` OS, `screen_count = 2`, `A = RIGHT`, `B = LEFT`). |
| **`Right Shift` + `F12` + `Y`** | **Record Screen Border Y** (both boards) | No | Yes | Records current cursor Y as top border (upper half) or bottom border (lower half) for mismatched monitor heights and saves config to flash. |
| **`Left Ctrl` + `Right Shift` + `C` + `O`** | **Enter / Exit Config Mode** | No | Yes | Reboots into `2E8A:107C` exposing the `DESKHOP` FAT drive (`config.htm`) + WebHID config interface (Chrome/Edge). Press again (or wait for the 5-minute idle timeout, reset by WebHID activity) to reboot back to normal mode. |
| **`Left Shift` + `Right Shift` + `F12` + `A`** | **Reboot Board A to BOOTSEL** (`RPI-RP2`) | No | Yes | Hardened in this fork (`F12` required so `LShift+RShift+A` can't trigger accidentally). |
| **`Left Shift` + `Right Shift` + `F12` + `B`** | **Reboot Board B to BOOTSEL** (`RPI-RP2`) | No | Yes | Sends `FIRMWARE_UPGRADE_MSG` over UART to Board B (`F12` required; ignored if `DISABLE_FW_UPGRADE = 1`). |

*\*`Right Ctrl + L` swallows the hotkey itself and injects each PC's OS-specific lock keystroke.*

### Quick Switching & Multi-Monitor Notes
- **Mouse edge-crossing:** Moving the cursor across the shared border (`A` = `RIGHT`, `B` = `LEFT` by default) switches both mouse and keyboard to the other PC automatically (blocked while holding any mouse button, or when Switch Lock / Gaming Mode is enabled).
- **Auto-failover & reboot resync:** If the active PC sleeps, shuts down, or unplugs (`2` consecutive offline heartbeats or `4 s` without peer heartbeats), DeskHop automatically fails over to the surviving online PC (edge-triggered, so you can still manually switch back). A rebooted board also resyncs `active_output`, `switch_lock`, `gaming_mode`, and `screen_count` from its peer on the first 1 Hz heartbeat.
- **Double-reset BOOTSEL (boards with `RST`/`RUN` button):** Double-tapping `RST` within `200 ms` enters RP2040 BOOTSEL mode (`RPI-RP2`) with `GP25` as USB mass-storage activity LED (`pico_bootsel_via_double_reset`).
- **Keychron wireless switch note:** On Keychron 2.4 GHz keyboards (e.g. K8 HE), set the 3-position mode toggle to **`G` (2.4 GHz)** to route through the `Keychron Link` dongle on Board A (not `BT` Bluetooth or `Cable` wired), and set the OS toggle to **`Win`** so `F12` hotkeys work directly without holding `Fn`.
- **Modifier safety:** Hotkeys check distinct left/right modifier bits (`Left Ctrl` ≠ `Right Ctrl`, `Left Shift` ≠ `Right Shift`; subset match on `report->modifier`).

---

## 2. Onboard LED Behavior (`GP25`)

DeskHop drives `GP25` (`GPIO_LED_PIN`) for both steady output indication and transient event feedback (`src/led.c`).

### 2.1 Steady-State Modes (`config.led_mode`, configurable via WebHID)

| Value | Mode Name | Onboard `GP25` Behavior |
| --- | --- | --- |
| **`0`** *(default)* | `LED_ACTIVE_OUTPUT` | **Solid ON** on the currently active board (`active_output == BOARD_ROLE`); **OFF** on the inactive board. |
| **`1`** | `LED_SHORT_IDLE` | Solid ON on the active board only while input occurred within the last **1 second**; OFF once idle > 1 s. |
| **`2`** | `LED_LONG_IDLE` | Solid ON on the active board only while input occurred within the last **120 seconds** (2 min); OFF once idle > 2 min. |
| **`3`** | `LED_STATUS_ONLY` | Normally **OFF**; only flashes for status events below. |
| **`4`** | `LED_DISABLED` | **Always OFF** (suppresses onboard steady state, `GP25` `toggle_led()` blinks, and automatic QMK/Keychron VIA RGB color updates; during a `blink_led()` window, `led_blinking_task()` still briefly sets keyboard lock LEDs to `0x07` before restoring them). |

### 2.2 Event & Mode Blink Patterns

| Trigger / State | Onboard `GP25` Pattern | Keyboard Lock LEDs | Where in Code |
| --- | --- | --- | --- |
| **Hotkey acknowledge** (any hotkey with Blink Ack = Yes) | **5 toggles × 80 ms** (~400 ms rapid burst), then restores steady state | All 3 lock LEDs (`Num`/`Caps`/`Scroll`) flash together, then restore | `src/keyboard.c`, `src/led.c` (`blink_led`, `led_blinking_task`) |
| **USB HID peripheral plugged in** (keyboard/mouse mounted on PIO-USB) | **5 toggles × 80 ms** on **both** boards (local + peer via `FLASH_LED_MSG`) | Flashes on keyboard board, then restores | `src/usb.c` (`tuh_hid_mount_cb`), `src/handlers.c` (`handle_flash_led_msg`) |
| **Config Mode active** (`2E8A:107C`) | Repeats the **5 × 80 ms blink burst every 1 second** continuously until exit or 5-minute idle timeout | Flashes every 1 s while in Config Mode | `src/tasks.c` (`heartbeat_output_task`) |
| **UF2 firmware upload via `DESKHOP` drive** *(staged in `FW_STAGING`)* | **Rapid flicker** during upload (`1,024` toggles, 1 per 256 B block), then **64 sector toggles** (1 per 4 KB sector) during verified commit → reboot | Unchanged | `src/ramdisk.c` (`tud_msc_write10_cb`), `src/utils.c` (`commit_staged_firmware`) |
| **Cross-board UART firmware auto-sync** *(staged in `FW_STAGING`)* | **64 steady sector toggles** while staging over UART (~20 s), then **64 fast sector toggles** during verified commit (~3.5 s) → reboot | Unchanged | `src/handlers.c` (`handle_response_byte_msg`), `src/utils.c` (`commit_staged_firmware`) |
| **RP2040 BOOTSEL mode** (`RPI-RP2`) | **USB mass-storage activity LED** (controlled by RP2040 ROM via `reset_usb_boot(1 << 25, 0)` or double-tap `RST`/`RUN`) | Off (USB host inactive) | `src/handlers.c`, `src/tasks.c`, `src/utils.c`, `CMakeLists.txt` |
| **`DH_DEBUG` boot role signature** *(debug builds only, before USB enum)* | **Board A:** 1 long pulse (`250 ms` ON / `150 ms` OFF)<br>**Board B:** 3 short pulses (`3 × 80 ms` ON / `80 ms` OFF) | Off (pre-USB) | `src/diag.c` (`diag_boot_blink`) |
| **`DH_DEBUG` USB attach / `b` probe command** *(debug builds only)* | **5 toggles × 80 ms** (on `b`, blinks both boards over UART) | Flashes, then restores | `src/diag.c` (`diag_core1_poll`, `tuh_mount_cb`) |

---

## 3. Keyboard Lock LED Behavior (Num / Caps / Scroll Lock)

| Setting (`config.kbd_led_as_indicator`) | Behavior |
| --- | --- |
| **`0`** *(default)* | **Per-PC OS passthrough:** DeskHop tracks `keyboard_leds_desired[A]` and `keyboard_leds_desired[B]` separately from each host PC's USB HID `SET_REPORT` LED messages, and Core 1's 30 Hz `led_sync_task()` syncs them to the attached keyboard using Report ID-aware `SET_REPORT` (`[report_id, leds]` for Report-ID interfaces like `Keychron Link` `itf=2` Report ID `1`, or `[leds]` for boot/non-ID keyboards — `src/led.c` `set_keyboard_leds`). |
| **`1`** *(WebHID option)* | **Caps Lock as active-output indicator:** Overrides the keyboard's **Caps Lock LED** (`OFF` = PC A active, `ON` = PC B active) while leaving Num Lock and Scroll Lock under normal OS control (`src/usb.c` `tud_hid_set_report_cb`). |
| *During any `blink_led()` event* | Temporarily flashes all 3 keyboard lock LEDs (`0x07`) in sync with `GP25` (5 × 80 ms), then immediately calls `restore_leds()` to put the active PC's real LED state back. |

---

## 4. Optional Automatic Keychron / QMK VIA RGB Backlight Indicator (`0xFF60:0x61`)

**Standard keyboards need no setup:** On any non-QMK/non-VIA keyboard, VIA detection never triggers and zero VIA USB packets are sent. To compile VIA RGB support out completely even on VIA keyboards, set `#define ENABLE_VIA_RGB_INDICATOR 0` in `src/include/user_config.h`.

When a QMK/VIA-compatible keyboard or wireless dongle (including wired QMK boards or **`Keychron Link` `3434:D030`** wireless `itf=3`) is attached (`src/usb.c` `tuh_hid_mount_cb`), Core 1's `led_sync_task()` (`src/led.c` `sync_via_rgb`) automatically sends 32-byte RAM-only (`_noeeprom`, zero EEPROM wear) VIA V3 RGB Matrix color commands (`[0x07, 0x03, 0x04, hue, sat]`) whenever the active PC or mode changes (disabled if `led_mode == LED_DISABLED`):

| DeskHop State | Priority | Keyboard RGB Color | HSV (`Hue, Sat`) |
| --- | --- | --- | --- |
| **Gaming Mode ON** (`Left Ctrl + Right Shift + G`) | Highest | **Red** | `H=0, S=255` |
| **Switch Lock ON** (`Right Ctrl + K`) | High | **Purple / Magenta** | `H=213, S=255` |
| **PC A Active** (`OUTPUT_A`) | Normal | **Cyan-Blue** | `H=150, S=255` |
| **PC B Active** (`OUTPUT_B`) | Normal | **Emerald Green** | `H=85, S=255` |

- **Effect & brightness preserved:** Uses Interrupt OUT on wired QMK boards and Control EP0 `SET_REPORT` on `Keychron Link`. Set your QMK/Keychron keyboard to a hue-aware RGB effect (e.g., **Solid Color**, **Breathing**, or **Reactive** — tap `Fn + Q` on Keychron boards to cycle effects) to display the active-output color rather than a rainbow cycle.
