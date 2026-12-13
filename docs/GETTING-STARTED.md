# Getting Started — Direct-Wire DeskHop (`main`)

End-to-end guide to wiring, building, flashing, configuring, and troubleshooting this direct-wired dual-RP2040 DeskHop fork.

**Related Docs:** [README](../README.md) · [Keyboard Shortcuts & LED Reference](SHORTCUTS-AND-LEDS.md)

---

## 1. Hardware Checklist & Clone Caveats

### Required Parts
- **2 × RP2040 Pico-pinout boards** (official Raspberry Pi Pico or 2–16 MB RP2040 clones — **not** Pico W and **not** RP2350/Pico 2).
- **Any standard USB or 2.4 GHz wireless keyboard and mouse** (QMK/VIA keyboards are *not* required — VIA RGB color sync is optional and auto-detected only if present).
- **2 × USB-A female breakout sockets** (for keyboard / mouse / wireless receivers).
- **4 × 27 Ω resistors** (series on PIO-USB `D+` and `D-` for both boards) + **2 × 4.7 µF ceramic capacitors** (≥10 V, `VBUS` to `GND` at each USB-A socket).
- **Optional:** 2 × 100–220 Ω series resistors at the `UART0 TX` ends (`Board A GP16`, `Board B GP12`) for ringing/ESD damping.
- **2 × USB data cables** (one per host PC).

### Critical Hardware & Clone Gotchas
- **Not compatible with Pico W:** Official Pico W repurposes `GP25` as the CYW43439 wireless SPI CS line (its onboard LED is on `WL_GPIO0`), so this firmware's `GP25` LED toggles will not work on Pico W.
- **Wire by PCB silkscreen label, not blind pin count:** Official Picos and most clones share the standard 40-pin layout, but some clones remap pins (e.g., `YD-RP2040` puts `GP29` on Pin 35 and `GP23` on Pin 37; Purple 16 MB clones shift GPIO positions). Always match `GP2`, `GP12`–`GP17`, `GND`, and `VBUS` on your board's silkscreen.
- **USB-C clone cable caveat:** Many budget USB-C RP2040 clones omit the two 5.1 kΩ `CC1`/`CC2` pull-down resistors. If a board refuses to power on with a USB-C-to-USB-C cable, use a **USB-A-to-USB-C data cable** instead.
- **Keep ADC pins out of the UART link:** RP2040 digital GPIOs (`GP0`–`GP25`) are 3.3 V fail-safe when one board is unpowered (Raspberry Pi app note `RP-004339`), whereas ADC pins (`GP26`–`GP29`) are **not**. Also avoid `GP0`/`GP1` on clones that strap them externally.

---

## 2. Wiring the Direct-Wire Harness (No Isolator)

> [!WARNING]
> **Never connect `VBUS`, `VSYS`, or `3V3` between Board A and Board B.** Each RP2040 must be powered solely from its own host PC's USB data cable, and both host PCs should share the same grounded AC outlet or power strip to prevent ground-loop potential across `GND`.

### Board-to-Board Harness (`UART0` + `GP2` Strap)

![Board-to-Board Direct-Wire Harness](wiring-harness.svg)

### PIO-USB Host Port (Same Wiring on Both Boards)

![PIO-USB Host Port Wiring](wiring-pio-usb.svg)

### Complete Pinout Table

| Wire | Board A (`OUTPUT_A`) | Board B (`OUTPUT_B`) | Purpose | Notes |
| --- | --- | --- | --- | --- |
| **W1** | Pin 21 (`GP16`, TX) | Pin 17 (`GP13`, RX) | `UART0` A → B | Runs at **`3,000,000` baud** (`clk_peri = 48 MHz`); optional 100–220 Ω series `Rs` at TX |
| **W2** | Pin 22 (`GP17`, RX) | Pin 16 (`GP12`, TX) | `UART0` B → A | Runs at **`3,000,000` baud**; optional 100–220 Ω series `Rs` at TX |
| **W3** | `GND` (Pin 23 / 18 / 3) | `GND` (Pin 18 / 23 / 3) | Common ground | Run alongside W1/W2 (all Pico `GND` pins are tied internally) |
| **S1** | Pin 4 (`GP2`) → Pin 3 (`GND`) | Pin 4 (`GP2`) open | Role strap | Checked first by `board_autoprobe()` (`LOW` = `OUTPUT_A`) |
| **H1** | Pin 40 (`VBUS`) → USB-A Pin 1 | Same on Board B | Peripheral 5 V | Add 4.7 µF ceramic cap (≥10 V) to `GND` at USB-A socket |
| **H2** | Pin 20 (`GP15`) → 27 Ω → USB-A Pin 2 | Same on Board B | PIO-USB `D-` | `PICO_RP2040_USB_DEVICE_ENUMERATION_FIX=0` protects `GP15` |
| **H3** | Pin 19 (`GP14`) → 27 Ω → USB-A Pin 3 | Same on Board B | PIO-USB `D+` | `DP_PIN_DEFAULT=14` (`DM = DP + 1`) |
| **H4** | Pin 18 (`GND`) → USB-A Pin 4 + shell | Same on Board B | Peripheral GND | Pin 18 sits right next to Pins 19/20 |

> [!NOTE]
> **Do not flash stock upstream `hrvach/deskhop` `.uf2` releases onto this wiring** (and do not flash this fork onto stock isolator PCBs). Stock upstream swaps `UART0` (`A = GP12/13`, `B = GP16/17`) and does not read the `GP2` role strap.

### Pre-Power Multimeter Continuity Checks (Recommended)

Unplug both PCs and both peripherals first, set your meter to resistance (Ω), and verify in order ("high" = open or many kΩ):

1. **Role strap:** Board A Pin 4 (`GP2`) to Pin 3 (`GND`) reads ~0 Ω; Board B Pin 4 to Pin 3 reads high.
2. **UART harness:** A Pin 21 (`GP16`) → B Pin 17 (`GP13`) and B Pin 16 (`GP12`) → A Pin 22 (`GP17`) read ~0 Ω (or `Rs` if fitted); A `GND` ↔ B `GND` reads ~0 Ω.
3. **No UART shorts:** On Board A, Pins 21–22, 21–23, 22–23 read high. On Board B, Pins 16–17, 16–18, 17–18 read high.
4. **Power isolation:** On each board, Pins 40 (`VBUS`), 39 (`VSYS`), and 36 (`3V3`) do **not** read ~0 Ω to `GND`; none of Board A's Pins 40/39/36 reads ~0 Ω to any of Board B's Pins 40/39/36.
5. **Host port (each board):** USB-A `VBUS` ↔ Pin 40 and `GND` ↔ Pin 18 read ~0 Ω; `D+` ↔ Pin 19 (`GP14`) and `D-` ↔ Pin 20 (`GP15`) read ~27 Ω.
6. **No host-port shorts (each board):** USB-A `VBUS` reads high to `D+`/`D-`/Pins 19–20 and not ~0 Ω to `GND`; `D+` to `D-` reads high.

---

## 3. Building the Firmware

### Option A: Zero-Setup Pre-Built CI Artifact or Docker
- **GitHub Actions artifact:** Download the latest `deskhop.uf2` from the [Actions tab](https://github.com/mkolodzej/deskhop/actions) (built on every push to `main` using the vendored SDK).
- **Docker (reproducible Linux build):**
  ```shell
  docker compose -f misc/docker.yml run --rm build_container
  ```

### Option B: Build Locally on Linux / macOS
Install the Arm embedded toolchain (`gcc-arm-none-eabi`, `libnewlib-arm-none-eabi`, `cmake`, `make`, `python3`), then run:

```shell
# Release build -> build/deskhop.uf2 (uses vendored SDK 1.5.1 by default, or PICO_SDK_PATH if set)
cmake -S . -B build -DDH_DEBUG=OFF -DDH_DEBUG_CDC_FLASH=OFF
cmake --build build -j
```

### Option C: Build Locally on Windows (Recommended Modern Stack: SDK 2.3.1 + Pico-PIO-USB 0.7.3)
1. Install:
   - **Arm GNU Toolchain** (`arm-none-eabi-gcc`, e.g. 12.2 or newer)
   - **CMake** (3.13+) and **MinGW-w64** (`mingw32-make`) or **Ninja**
   - **Python 3**
2. *(Recommended)* Install **`pico-sdk 2.3.1`** (with `TinyUSB 0.18.0` submodule), **`Pico-PIO-USB 0.7.3`**, and **`picotool 2.3.1`**, and point `PICO_SDK_PATH`, `PICO_PIO_USB_DIR`, and `picotool_DIR` at them via environment variables or `-D` flags. (If omitted, `CMakeLists.txt` automatically falls back to the vendored SDK 1.5.1 + Pico-PIO-USB 0.5.3.)
3. Build:
   ```powershell
   # Release firmware -> build/deskhop.uf2 (daily use)
   cmake -G "MinGW Makefiles" -S . -B build -DDH_DEBUG=OFF -DDH_DEBUG_CDC_FLASH=OFF
   cmake --build build -j 8

   # Verify custom pinout metadata & build variant before flashing
   picotool info -a build/deskhop.uf2
   ```

---

## 4. First-Time Flashing (Both Boards)

Both boards run the **exact same `deskhop.uf2` image** (role A vs. B is detected automatically at boot from the `GP2` strap).

1. Put **Board A** into RP2040 BOOTSEL mode (hold the `BOOTSEL` button while plugging in USB) so the `RPI-RP2` drive appears.
2. Flash `build/deskhop.uf2` using either method:
   - **Recommended (`picotool`):**
     ```shell
     picotool load -v -x build/deskhop.uf2
     ```
   - **Drag-and-drop:** Copy `build/deskhop.uf2` onto the `RPI-RP2` drive and wait ~3 seconds for `RPI-RP2` to unmount and `1209:C000` to enumerate.
     *(Gotcha: on Windows, a single Explorer/CLI copy to `RPI-RP2` can occasionally leave the drive mounted without rebooting. Verify `RPI-RP2` actually disappears — if it stays mounted, copy the `.uf2` a second time or use `picotool`.)*
3. Repeat steps 1–2 for **Board B**.
4. **Clear any stale flash config (important if upgrading from older/upstream builds):**
   Once both boards are connected and your keyboard is plugged into Board A, press:
   ```text
   Right Shift + F12 + D
   ```
   Both boards erase `FLASH_CONFIG` (`0x101FF000`) and reload this fork's clean defaults (`OS = WINDOWS`, `screen_count = 2`, `A = RIGHT`, `B = LEFT`).

---

## 5. Peripheral Setup & First Verification

1. Plug your **keyboard** (or 2.4 GHz wireless receiver such as `Keychron Link`) into Board A's PIO-USB port, and your **mouse** (or receiver) into Board B's PIO-USB port.
   - **Power note:** High-draw keyboards (e.g., 500 mA RGB/Hall-Effect boards) should plug directly into the PIO-USB port without cascading unpowered USB hubs upstream of Board A.
   - **Tri-mode wireless keyboards (Keychron, etc.):** Flip the physical mode switch to **`G` (2.4 GHz)** so the keyboard talks to its dongle on Board A (not `BT` Bluetooth or wired `Cable`), and flip the OS toggle to **`Win`** so `F12` sends `F12` directly instead of a media key.
2. **Verify board-to-board link:**
   - Plugging a peripheral into either board blinks **`GP25` 5 times on BOTH boards**.
   - At idle, **Board A's `GP25` LED is solid ON** (`OUTPUT_A` active) and **Board B's LED is OFF**.
   - Press **`Left Ctrl + Caps Lock`**: the solid LED swaps between Board A and Board B immediately.
   - **Optional QMK/VIA RGB:** If you use a QMK/VIA keyboard (wired or `Keychron Link` 2.4 GHz) set to a hue-aware RGB effect (Solid / Breathing / Reactive — `Fn + Q` on Keychron), the backlight automatically changes color (**Cyan-Blue** = PC A, **Emerald Green** = PC B, **Purple** = Switch Lock, **Red** = Gaming Mode). Standard non-VIA keyboards simply ignore this with zero extra USB traffic; set `#define ENABLE_VIA_RGB_INDICATOR 0` in `src/include/user_config.h` if you want to compile it out completely.
   - Move the mouse across the shared screen border (`A` right edge ↔ `B` left edge) to confirm seamless cursor switching.

See **[`docs/SHORTCUTS-AND-LEDS.md`](SHORTCUTS-AND-LEDS.md)** for all 13 keyboard shortcuts and LED patterns.

---

## 6. Multi-Monitor Setup & Optional WebHID Config

### Dynamic Windows Monitor-Count Sync (`tools/screen_count_sync.py`)
Windows restricts HID absolute coordinates on multi-monitor desktops, so DeskHop needs to know how many monitors each Windows PC currently has attached. This fork defaults to **`2` screens** when no host reports, and exposes a restricted RAM-only Vendor HID endpoint (`1209:C000`, `0xFF00:0x10`) so a lightweight, **non-admin** helper can push live monitor counts whenever monitors are docked, undocked, or toggled.

> [!TIP]
> **Install on *both* PC A and PC B** if both Windows PCs can change monitor counts (for example, a laptop on PC B docking/undocking or turning a secondary display off). Each DeskHop board only sees its own USB host PC and forwards that PC's count to the peer over UART; any PC without the script falls back to `2` screens (or its saved WebHID config).

Run on **each Windows PC whose monitor count changes dynamically** (zero third-party packages, Python 3 stdlib + Win32 `ctypes` only):

```powershell
# 1. Verify Windows detects DeskHop's Vendor HID interface and your active monitor count
python tools/screen_count_sync.py --status

# 2. Push the current monitor count once to confirm it works
python tools/screen_count_sync.py --once -v

# 3. Install silent per-user auto-start (HKCU\...\Run — no Administrator / UAC required)
python tools/screen_count_sync.py --install-startup

# 4. Start it right now in the background (or log out/in)
python tools/screen_count_sync.py --start
```

To stop a running daemon or remove auto-start later: `python tools/screen_count_sync.py --stop` and `python tools/screen_count_sync.py --uninstall-startup`. Logs and PID state live under `%LOCALAPPDATA%\DeskHop\`.

### Screen Height Alignment & WebHID Config Mode
- **Mismatched monitor heights:** Park the cursor on the larger monitor at the top/bottom edge of the smaller monitor and press **`Right Shift + F12 + Y`** to save the Y offset to flash.
- **WebHID Config Mode (Chrome / Edge only):** Press **`Left Ctrl + Right Shift + C + O`** → Board A reboots into `2E8A:107C` and mounts a `DESKHOP` USB drive containing `config.htm`. Open `config.htm` in Chrome/Edge to adjust OS per output (`WINDOWS`/`LINUX`/`MACOS`), screen side (`LEFT`/`RIGHT`), `led_mode`, `kbd_led_as_indicator`, or `jump_threshold`, then click **Save** and **Exit** (or press the shortcut again).

---

## 7. Future Firmware Updates (Single-Board Staged OTA)

Once both boards are running this firmware, you **only need to flash Board A** for future updates:

1. **Increment `VERSION_MINOR`** in [`CMakeLists.txt`](../CMakeLists.txt) (required — Board B only pulls an update when Board A advertises a higher firmware version in its 1 Hz heartbeat).
2. Rebuild `build/deskhop.uf2`.
3. Flash **only Board A** using any of these three methods:
   - **Config Mode drag-and-drop:** Press **`Left Ctrl + Right Shift + C + O`**, drag `build/deskhop.uf2` onto the `DESKHOP` drive (stages into `FW_STAGING`, verifies magic `0xF00D` + CRC32, commits, and reboots).
   - **Keyboard BOOTSEL + `picotool`:** Press **`Left Shift + Right Shift + F12 + A`**, then run `picotool load -v -x build/deskhop.uf2`.
   - **Double-reset button (boards with `RST`):** Double-tap `RST` within 200 ms to enter `RPI-RP2` BOOTSEL mode (`GP25` flashes as mass-storage activity LED).
4. **Automatic Board B sync:** When Board A reboots with the newer version, Board B automatically pulls the 256 KB image over UART into `FW_STAGING` (**64 steady LED pulses**, ~20 s), verifies magic `0xF00D` + CRC32, commits to running flash (**64 fast LED pulses**, ~3.5 s), and reboots. If interrupted mid-transfer, Board B cleanly aborts after 20 retries without touching its running firmware.

---

## 8. Troubleshooting & `DH_DEBUG` Diagnostics

| Symptom | Likely Cause & Fix |
| --- | --- |
| Board won't power on with USB-C cable | Clone omits 5.1 kΩ `CC1`/`CC2` resistors — switch to a **USB-A-to-USB-C** data cable. |
| Mouse won't reach 2nd monitor on Windows | Check Output A/B screen sides (`A.pos` / `B.pos`) in WebHID Config Mode (`Left Ctrl + Right Shift + C + O`): DeskHop only transitions to a 2nd monitor on the edge **away** from the PC-to-PC border (default is `A=RIGHT, B=LEFT`; if PC A's 2nd monitor is to the **left** of its primary, set `A=LEFT, B=RIGHT`). Also verify `python tools/screen_count_sync.py --status`, wipe stale flash config (`Right Shift + F12 + D`) if `OS` is wrong, or press **`Left Ctrl + Right Shift + G`** (Gaming Mode) to test pure relative passthrough. |
| Keyboard completely unresponsive or hotkeys ignored | Check wireless mode switch (`G` / 2.4 GHz vs `BT` Bluetooth or wired), verify `Win` OS toggle (`F12` vs media key), and remember left/right modifiers are distinct (`Left Ctrl` ≠ `Right Ctrl`). |
| QMK / Keychron VIA RGB doesn't change color | Put keyboard on a hue-aware RGB effect (Solid Color, Breathing, or Reactive — `Fn + Q` on Keychron) and verify `config.led_mode != LED_DISABLED`. |
| Boards don't communicate (only one board blinks on plug-in) | Check `W1` (`A GP16 → B GP13`), `W2` (`B GP12 → A GP17`), common `GND` (`W3`), and `GP2 → GND` on Board A **only**. For logic analyzers, set baud to **`3,000,000` 8N1** (clamped from 48 MHz `clk_peri`). |
| `RPI-RP2` drive stays mounted after copying `.uf2` | Copy the `.uf2` a second time, or flash with `picotool load -v -x build/deskhop.uf2`. |

### Live USB CDC Diagnostics (`DH_DEBUG`, Bench Debugging Only)

> [!CAUTION]
> **Never run `DH_DEBUG` for daily use.** Debug telemetry logs local keyboard scancodes/modifiers over USB CDC even when the inactive PC is listening. Always re-flash the Release `build/deskhop.uf2` (`-DDH_DEBUG=OFF`) when finished debugging.

```powershell
# Build diagnostic firmware -> build-debug/deskhop.uf2
cmake -G "MinGW Makefiles" -S . -B build-debug -DDH_DEBUG=ON -DDH_DEBUG_CDC_FLASH=ON
cmake --build build-debug -j 8

# Stream live telemetry from all attached DeskHop CDC COM ports
python tools/diag_monitor.py
```

Interactive commands in `diag_monitor.py`:
- **`s`** — status snapshot (`role`, `active`, `OS`, `SC`, `UART` RX/TX/bad/`RSR`, `KBD`/`MSE` counters, `VIA` state, stack/queue watermarks)
- **`h`** — hardware identity (`RP2040` silicon/ROM rev, QSPI flash JEDEC ID & size, `GP23`/`GP24`/`GP29` + `ADC3`)
- **`b`** — blink both boards over UART (end-to-end link check)
- **`t`** — toggle active output (`A` ↔ `B`)
- **`l` / `w` / `p` / `k` / `x`** — UART loopback, wire probe, RX sample, TX break, and GPIO pin scan
- **Reboot one board to BOOTSEL over CDC:** `python tools/diag_monitor.py --port COMx --cmd flash --duration 2`
