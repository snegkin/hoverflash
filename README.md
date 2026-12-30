# hoverflash

[Русская версия](README.ru.md)

Flashing, firmware builds and diagnostics for single-board hoverboard mainboards over ST-Link + OpenOCD.
The firmware is [hoverboard-firmware-hack-FOC](https://github.com/EFeru/hoverboard-firmware-hack-FOC);
the `foc/` submodule is a fork with the `at32-board-variant` branch, which adds:

- AT32F403 boards and a GD32F103 board with a different pinout;
- builds from a board description file (`-DBOARD_CUSTOM` + a generated `board_custom.h`);
- a bench mode (`BENCH_CMD`): the debugger drives the throttle for the first motor runs, no handles needed.

Split boards (one board per motor, GD32F130) use
[Hoverboard-Firmware-Hack-Gen2.x-GD32](https://github.com/RoboDurden/Hoverboard-Firmware-Hack-Gen2.x-GD32)
instead: the `gen2/` submodule, a fork with the `hoverflash` branch (Linux build fixes and the GD32F130 SPL,
so plain `make` works without Keil or PlatformIO).

The interface is English by default; Russian: `--lang ru` or `./hoverflash.py config lang ru`.

> **Safety.** A hoverboard mainboard drives motors of several hundred watts. Do the first runs with the
> wheels in the air and a current-limited bench power supply. No warranty (GPLv3).

## Install

### Release (no Python needed)

Download the archive for your system from [Releases](../../releases) and unpack it anywhere: it is a portable
folder with the `hoverflash` program, OpenOCD, board files, firmware sources and **prebuilt firmware** for every
board with the default settings (`firmware/`). Logs, backups and your setups are kept in the same folder.

```
hoverflash doctor                                  # Windows: hoverflash.exe doctor
hoverflash flash firmware/hovercar_stm32.bin       # a prebuilt firmware: no compiler needed
hoverflash tools install                           # only to build your own (setup menu): ~180 MB
```

- **Linux:** USB access to the ST-Link needs udev rules:
  `sudo cp tools/xpack-openocd-*/openocd/contrib/60-openocd.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules`,
  then replug the adapter. `make` comes from the system (`sudo apt install make`).
- **Windows:** the ST-Link needs ST's driver (STSW-LINK009) or WinUSB set with Zadig. `tools install` also brings `make`.
- **macOS:** built, but not tested with hardware yet; `make` comes with `xcode-select --install`.

`tools install` downloads pinned [xPack](https://xpack-dev-tools.github.io/) builds (ARM GCC 14.2.1, OpenOCD,
make for Windows), checks their sha256 and keeps them in `tools/`.

### From source

Python 3.11+:

```
sudo apt install openocd gcc-arm-none-eabi make git      # or: ./hoverflash.py tools install
git clone --recursive <this repository>
cd hoverflash && ./hoverflash.py doctor
```

An ST-Link with up-to-date firmware: `doctor` shows its version. A clone with V2J28 could not read
the MCU memory; updating it with ST STSW-LINK007 fixed that.

Settings live in `~/.config/hoverflash/config.toml`:

| Key | Meaning | Default |
|---|---|---|
| `lang` | interface language: `en` or `ru` | `en` |
| `foc_dir` | FOC sources | the `foc/` submodule |
| `gen2_dir` | Gen2.x sources (split boards) | the `gen2/` submodule |
| `wait` | seconds to wait for the board to power on | 60 |

Use `./hoverflash.py config` to show them and `config KEY VALUE` to change one.
The environment variables `HOVERFLASH_LANG`, `HOVERFLASH_FOC_DIR` and `HOVERFLASH_GEN2_DIR` override the file.

## Supported boards

Each board is described by `boards/<name>.toml`, which holds:

- pins: power latch, button, buzzer, LED, charger, battery, DC link currents;
- the halls of both bridges;
- MCU quirks;
- battery calibration;
- wheel direction.

`build --board NAME` builds FOC from that file. `--legacy-variant` builds with the old `BOARD_VARIANT`
instead; for the known boards the two builds are byte-identical.

```
./hoverflash.py board list                       # known boards
./hoverflash.py board show at32                  # description
./hoverflash.py board new myboard --from gd32b latch=PC13 buzzer=PC15   # new board
./hoverflash.py board set myboard hall_left=PB5,PB6,PB7 invert_left=true
./hoverflash.py board header myboard             # what the compiler gets
./hoverflash.py calibrate-battery --volts 38.0   # on running FOC, voltage from a PSU/multimeter
./hoverflash.py spin --motor L --search --save   # store the found hall order in the board file
```

After `board set`, `calibrate-battery` or `--save`, rebuild and reflash the firmware.

What is where on each board (connectors, SWD, buzzer, LED, what was verified) is in `boards/<name>.md`
(in Russian): [stm32](boards/stm32.md), [at32](boards/at32.md), [gd32b](boards/gd32b.md),
[gd32](boards/gd32.md), [alt1](boards/alt1.md), [tt-sd22](boards/tt-sd22.md).

| Board | MCU | BOARD_VARIANT | Notes |
|---|---|---|---|
| stm32 | STM32F103RCT6 | 0 | The stock firmware is usually read-protected, so `unlock` it first. Motors verified on the bench. |
| gd32  | GD32F103RCT6  | 0 | Same pinout as stm32; SWD IDCODE 0x2ba01477. |
| at32  | AT32F403 (Cortex-M4) | 2 | Power latch PC9, active buzzer PA15, no LED. Halls of the far wheel (long cable) PB3/PB4/PB5 (not PB5-7!), of the near one PC10-12. Current offsets are calibrated with the bridge on. Flash is written through registers (openocd does not know AT32). Motors verified. |
| gd32b | GD32F103RCT6, other pinout | 3 | Latch PC13, button PC14, buzzer PC15, battery PC0, halls PB6-8 and PC9/PC10/PA12, DC current PA1/PC2. `probe` cannot tell it from gd32, so name the board explicitly. SWD header: GND, 3V3, SWDIO, SWCLK. Motors verified. |
| tt-sd22 | GD32F130C8T6 ×2 | — | Split board pair TT-SD2.2, Gen2.x layout 2.1.1. Power latch, buzzer, battery, motors on the bench and master ↔ slave link verified; riding with handles not yet. |

## Split boards (Gen2.x)

A split board pair has one board per motor; the master reads the handles and drives the slave over UART.
Its board file names only the Gen2.x layout (`firmware = "gen2"`, `layout = "2.1.1"`), the pins live in
the firmware (`gen2/HoverBoardGigaDevice/Inc/defines/defines_2-T-L.h`).

```
./hoverflash.py build gen2-master --board tt-sd22   # → firmware/gen2-master_tt-sd22.bin
./hoverflash.py build gen2-slave  --board tt-sd22   # → firmware/gen2-slave_tt-sd22.bin
```

`gen2-master` is the cart (`PILOT_CART` in the Gen2.x fork, the same logic as VARIANT_HOVERCAR in FOC): brake handle
on PA2, throttle on PA3 of the master-slave header, handles powered from 3.3 V of the SWD header; the slave hangs on
the master's spare UART header PB6/PB7 (move the stock cable there, all 4 wires, TX↔RX crossed). Releasing the
throttle slows the cart down (PWM 0 shorts the phases), the brake pushes against the motion and fades out at
standstill, a double brake press at standstill toggles reverse (it beeps in reverse). Parked (handles released, wheel still) for 10 s, both bridges
switch off: the idle current of ~70 mA per board drops to ~0 and the wheels roll freely; the time is in the `setup`
menu. The original Gen2.x mode (speed + steering) is in the `setup` menu too.

Handle calibration uses the Gen2.x config mode: power on the master holding the button for more than 2 s (it
beeps), release; then 5 s steps with a 2 s melody between them: both handles released → brake fully pressed →
brake released → throttle fully pressed → throttle released. It is stored in flash; the motors stay off meanwhile.

For GD32F130 `probe`, `identify` (compares the pins of the running stock firmware with the
Gen2.x 2.1.x layouts), `unlock`, `flash`, `spin` (with the `gen2-bench` firmware) and `calibrate-battery` work;
`test` and `monitor` are FOC only.

## Wiring

The SWD header, top to bottom, is usually **3V3, SWCLK, GND, SWDIO**. Connect SWCLK, SWDIO and GND.
**Do not connect the adapter's 3V3**: the board runs from its own battery or PSU.
For the first checks use a 36–40 V PSU limited to 0.5–1 A, with the motors disconnected.

The board turns on with a **short** button press and then holds its own power; holding the button turns it off.
While the debugger halts the core, power stays on, so writing needs no reset.
After writing the MCU restarts and the latch releases: power the board on with the button.

## From a stock board to a ride

In short:

```
./hoverflash.py doctor                       # environment and ST-Link
./hoverflash.py probe                        # which MCU, protection, what is flashed, what to do next
./hoverflash.py identify                     # which pinout: BEFORE erasing the stock firmware
./hoverflash.py backup                       # copy of the stock firmware (if not protected)
./hoverflash.py unlock                       # only if protected: ERASES the firmware
./hoverflash.py build bench --board stm32    # bench firmware → firmware/bench_stm32.bin
./hoverflash.py flash firmware/bench_stm32.bin
./hoverflash.py spin --motor L               # motor check (see "First motor runs")
./hoverflash.py build hovercar --board stm32 # riding firmware (or setup → build --setup NAME)
./hoverflash.py flash firmware/hovercar_stm32.bin
./hoverflash.py test                         # self-test of the running firmware
```

Step by step (a real session with the command output, in Russian: [example.md](example.md)):

1. **Connect and power on.** SWD (see "Wiring"), a bench supply at 36–40 V limited to 2 A (or the battery),
   motors disconnected for now. Switch the board on by the button. `probe` waits `--wait` seconds for it.
2. **`probe`**: the MCU, protection, UID, which firmware fits it (FOC or Gen2.x); if hoverflash flashed this
   board before, which file. It ends with a hint for the next step.
3. **`identify`**: while the stock firmware runs, finds the pinout from its pin setup. Works with protected
   firmware too (only registers are read). After `unlock` the stock firmware is gone and there is nothing to read.
   If the pinout matches a known board in `boards/`, use `--board NAME` from here on. If not, it is a new board:
   `board new NAME --from stm32` and edit the pins (see "Pinout detection").
4. **`backup`** (if not protected): a copy of the stock firmware in `backups/`. A protected one cannot be read.
5. **`unlock`** (if protected): removes the protection and **erases** the stock firmware for good.
   - STM32/GD32F103: the new state takes effect after a **full power-off** (switch off the supply, not the button).
   - After the erase the board has no firmware and so no self-hold: it runs **only while the button is held**.
     Write the first firmware holding the button: `flash` waits for the board and takes a few seconds.
   - In one go: `unlock --flash firmware/bench_stm32.bin` removes the protection, waits for the power cycle
     and writes the file.
6. **The first firmware is the bench one**, not the riding one:

   | Board | First firmware | What to check |
   |---|---|---|
   | FOC (stm32, at32, gd32b, …) | `build bench --board NAME` | `spin` each motor: hall order, direction |
   | Gen2.x (tt-sd22) | `build gen2-idle --board NAME` on both | self-hold, button, battery voltage; then `gen2-bench` + `spin` |
   | new pinout | `build bench --board NAME` | `spin --search`: tries the hall orders |

   The bench firmware turns a motor only on a `spin` command (pulse ≤1 s, low throttle); no handles needed.
   Prebuilt firmware for the known boards is in the release too (`firmware/` in the archive).
7. **Riding firmware**: `build hovercar --board NAME`, or your own behaviour: `setup` → `build --setup NAME`.
   **Flash it only with the handles connected**: floating ADC inputs read as 60–90 % throttle.
   Handles go to the left sideboard cable (4 wires, next to the long hall cable): brake PA2, throttle PA3, powered from **3.3 V** (not 5 or 15 V).
8. **`test`**: self-test: main loop, power, current and hall sensors, handles.

   `flash` over running FOC sometimes fails ("timeout waiting for algorithm", seen on GD32F103): the flash is
   erased by then. `flash` then waits until you hold the power button (it reads the button pin over SWD) and
   writes again after a reset: keep the button held until "Done".
9. **Handle calibration** (FOC): wheels at rest; hold the power button for more than 5 s and release after the
   long beep; within 20 s move both handles to their ends a few times and let go; press the button briefly (or
   wait 20 s). The values are kept in flash. `unlock` erases them, and on AT32 every write does too (the
   whole flash is erased there): calibrate again afterwards. With the ignition key (`POWER_KEY`) there is no
   button, so no calibration by the button either.
10. **A run with the wheels in the air**, then on the ground.

Before writing, `flash` makes a backup in `backups/`: dated, without duplicates.
After writing it verifies byte by byte and records which firmware the board runs (by UID, in
`firmware/flashed.json`). `test` and `monitor` use that record to find variable addresses in the ELF.

## Pinout detection (`identify`)

The same MCU appears on boards with different pinouts, so `probe` cannot tell the FOC variant.
`identify` reads the pin, timer and ADC setup of the **running** firmware and compares it with the
known board files:

- it only reads, and the core is not halted;
- read protection does not get in the way, because it locks only the flash.

The most reliable sign is the power latch: an output that reads 1 while the board is on.

Run it **before** `unlock`: after erasing, all pins are in the reset state and there is nothing to compare.
If there is no confident match, do not flash FOC; find the pins first. The command prints candidates
and saves the registers to `logs/`.

## Behaviour menu (`setup`)

`./hoverflash.py setup [NAME]` is a text menu: pick the board and the handles, then choose what the cart
does: what happens when the throttle is released (engine-like braking, coasting, adjustable electric
brake, speed control), standstill hold, driving modes at power-on, motor control type, current and
speed limits, battery cells, beeps, auto power-off. Only what the board's firmware and the chosen handles
offer is listed; the rest is shown as "not available here" with the reason (e.g. Gen2.x has no adjustable
electric brake).

**Power: button or ignition key.** The default is the power button: the board switches on by the button, holds
its power itself (self-hold) and switches off by the button or when idle. "Ignition key" (`POWER_KEY` in both
firmwares): the key is wired in place of the button and keeps its contacts closed while on.

- FOC: the self-hold works as usual and the button input is read by the ADC (ADC3): key off gives the power-off
  melody and the board turns off, the motors coast. Low battery or overheating: the motors stop and the board
  beeps once a second until the key is turned off. Needs the button on PA0-PA3 (stm32, at32); not offered for
  other boards. Why not just "no self-hold": the button input is a divider from the battery, and below ~36 V the
  button circuit alone cannot hold the board, it keeps rebooting (ticking in the buzzer). Verified on stm32.
- Gen2.x: no self-hold, the button is ignored, the key alone holds the power. Not yet tried at a low voltage.
  On split boards the key must close the button circuits of both boards.

No idle power-off in this mode, no handle calibration by the button.

The choice is saved as `setups/NAME.toml` (not in git). `m` in the menu saves and builds; later:

```
./hoverflash.py build --setup NAME     # Gen2.x: builds the master and the slave together
./hoverflash.py setup NAME --show      # the setup and the config.h edits it makes
```

The defaults are those of the plain profiles: `build --setup` with untouched options gives the same
binary as `build hovercar --board ...`.

## Build profiles

| Profile | What it does |
|---|---|
| `hovercar` | Throttle and brake (hall). Reverse: double brake press at standstill. Brakes when the throttle is released (VLT_MODE). |
| `hovercar-ebrake` | The same, in torque mode, with an adjustable electric brake. |
| `throttle-only` | A single throttle, forward only. |
| `bench` | Bench mode: the `spin` command drives the throttle through the debugger, handles are ignored. |

Options: `--cells N` (battery cells), `--imax A`, `--nmax rpm`, `--mode vlt|trq|spd`, `--tag`.
`--set NAME=VALUE` and `--unset NAME` work on any `#define` in `config.h`.
`.elf` and `.json` files (parameters, FOC commit, sha256) are written next to the `.bin`.

> **Safety.** Do not connect motors to a flashed board before the handles are connected. Floating ADC
> inputs read as ~65–87 % of travel and may land in the working range, with no ADC timeout.
> `test` warns about this ("Handle at rest").

The handles go to the **left** sideboard cable: input 1 (brake) is PA2, input 2 (throttle) is PA3.
Power the handles from **3.3 V**: the cable also carries 12/15 V, and the inputs cannot take even 5 V.

To calibrate the handles:
1. Hold the power button for more than 5 s and release it after the beep. Do not touch it for the next
   second: a second press there starts another mode (current and speed limits).
2. Press both handles fully several times, then **release them and wait 1–2 s**.
3. Short-press the button (or wait for the 20 s timeout).

FOC takes the rest position from the moment the calibration ends. If a handle is still pressed then, that input
counts as "not moving" and is switched off; if both are off, the whole calibration is silently rejected.
An input without a handle tied to GND (e.g. PA2 until the brake handle arrives) is switched off by the
calibration too: the throttle works, the brake and the reverse (double brake press) do not.
Check the result: `test` stops warning "calibration needed".

## First motor runs (bench)

For a new board or pinout, start with the bench firmware. The debugger drives the throttle, no handles
are needed, and pulses last at most 1 s:

```
./hoverflash.py build bench --board gd32b && ./hoverflash.py flash firmware/bench_gd32b.bin
./hoverflash.py spin --motor L                    # one pulse, throttle 50 (at most 100 of 1000)
./hoverflash.py spin --motor L --throttle 70 --search   # try every hall order and connector assignment
```

After each pulse the script gives a diagnosis from the speed, the hall sensors, and the motor current
split into `iq` (torque) and `id` (flux):

| Diagnosis | Meaning |
|---|---|
| spins smoothly | everything is right |
| jerks | the hall order is wrong |
| held or jammed | torque is there, but no rotation |
| wrong hall order | current flows, but torque is against the command or mostly `id` |
| no current | phases, bridge, or too little throttle |

Autostop zeroes the throttle immediately when:

- the wheel stands still at more than 0.5 A for over ~120 ms;
- the speed exceeds `--rpm-max` (default 60);
- the firmware reports a motor error.

So the wheels can lie free instead of being held, and the search runs by itself.

Other protections:

- the firmware caps the throttle (`BENCH_CMD_MAX` = 100) and the motor current (3 A);
- the script sends a heartbeat every ~40 ms, and without it the firmware zeroes the throttle within 0.3 s;
- the PSU needs a 2 A limit: at 1 A the voltage sags when a motor starts, and the board turns off on undervoltage.

Direction: with forward throttle the left wheel turns counter-clockwise (seen from outside) and the right
one clockwise. This holds on every board verified so far (stm32, at32, gd32b): the wheel far from the
board (long hall cable) is the left one. If the cart goes backwards, swap the wheels or run
`board set NAME invert_left=true invert_right=true`.

## Diagnostics and logs

Every run writes a log to `logs/`, with the full openocd output. On errors the script suggests likely
causes; `./hoverflash.py explain [log]` analyses a saved log.

FOC beeps:

| Beeps | Meaning |
|---|---|
| 1 low | motor error (halls/phases) |
| 2 low | handles not connected or not calibrated (ADC timeout) |
| 5 low | overheating |
| fast medium | low battery |
| fast high | driving backwards |

## Development

Releases: push a tag `vX.Y.Z`; GitHub Actions builds the archives on Linux, Windows and macOS
(`scripts/build_release.py`: tests, PyInstaller, prebuilt firmware, smoke build) and creates a **draft** release.

```
python3 -m unittest discover -s tests      # tests, no adapter needed
python3 -m hf.i18n --update                # add new strings to hf/locales/ru.po
```

Messages in the code are English and wrapped in `_()`; translations live in gettext `.po` files.

## License

GPLv3, same as hoverboard-firmware-hack-FOC.
