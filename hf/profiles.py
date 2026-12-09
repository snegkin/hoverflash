"""Build profiles for different control setups.

Each profile: firmware family (foc — single-board mainboards, gen2 — split boards; must match the
board file) + FOC variant (foc only) + config.h edits.
  set   — {NAME: value}: lines '#define NAME ...' (commented out too) become
          '#define NAME value'; value "" just enables the flag.
  unset — [NAME, ...]: comment out every '#define NAME'.
title/wiring are translated when shown (N_ marks them for the catalog).
"""

from .i18n import N_

PROFILES = {
    "hovercar": {
        "firmware": "foc",
        "variant": "VARIANT_HOVERCAR",
        "title": N_("Throttle + brake (hall), reverse by double brake press, braking when the throttle is released"),
        "wiring": N_("Left sideboard cable: brake → PA2 (input 1), throttle → PA3 (input 2), handles powered from 3.3 V (NOT 15 V!)."),
        "set": {},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "hovercar-ebrake": {
        "firmware": "foc",
        "menu": False,              # the setup menu has this as an option of hovercar
        "variant": "VARIANT_HOVERCAR",
        "title": N_("Like hovercar, but torque mode + adjustable electric brake when the throttle is released"),
        "wiring": N_("Same as hovercar."),
        "set": {"CTRL_MOD_REQ": "TRQ_MODE", "ELECTRIC_BRAKE_ENABLE": "",
                "ELECTRIC_BRAKE_MAX": "100", "ELECTRIC_BRAKE_THRES": "120"},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "bench": {
        "firmware": "foc",
        "menu": False,              # not a driving setup
        "variant": "VARIANT_HOVERCAR",
        "title": N_("BENCH: throttle and hall order are set by the spin command via the debugger, handles are ignored. "
                   "Not for riding"),
        "wiring": N_("No handles needed. Wheels in the air, bench PSU with a 1-2 A current limit."),
        "set": {"BENCH_CMD": "", "I_MOT_MAX": "3"},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "throttle-only": {
        "firmware": "foc",
        "variant": "VARIANT_ADC",
        "title": N_("Single throttle (hall/potentiometer), forward only, braking on release"),
        "wiring": N_("Left sideboard cable: throttle → PA3 (input 2), handle powered from 3.3 V (NOT 15 V!). Input 1 unused."),
        "set": {"PRI_INPUT1": "0, 0, 0, 4095, 0"},
        "unset": [],
    },
    # --- Gen2.x split boards: one board per motor; the master reads the inputs and drives the slave over UART
    "gen2-master": {
        "firmware": "gen2",
        "title": N_("Split board, MASTER: cart with hall brake and throttle handles (REMOTE_ADC + PILOT_CART): "
                   "reverse by a double brake press at standstill, slows down when the throttle is released"),
        "wiring": N_("Master-slave header of the master: brake → PA2, throttle → PA3, handles powered from 3.3 V of the "
                    "SWD header (NOT 5/15 V of that header!). The slave is connected to the master's spare UART "
                    "header PB6/PB7 (TX↔RX crossed). Calibrate the handles before the first ride."),
        "set": {"MASTER": "", "REMOTE_ADC": "", "PILOT_CART": ""},
        "unset": ["SINGLE", "REMOTE_DUMMY"],
    },
    "gen2-slave": {
        "firmware": "gen2",
        "pair_of": "gen2-master",   # the setup menu builds it together with the master
        "title": N_("Split board, SLAVE: driven by the master over UART"),
        "wiring": N_("Own master-slave header (PA2/PA3) to the master's spare UART header PB6/PB7, TX↔RX crossed."),
        "set": {"SLAVE": ""},
        "unset": ["SINGLE", "REMOTE_DUMMY"],
    },
    "gen2-bench": {
        "firmware": "gen2",
        "menu": False,
        "title": N_("Split board, BENCH: the motor is driven over SWD only (spin), short pulses; "
                   "hall order search, DC current limit 3 A"),
        "wiring": N_("Motor and halls on this board; nothing on the UART headers. Without the debugger's "
                    "heartbeat the motor is off."),
        "set": {"SINGLE": "", "REMOTE_BENCH": "", "DC_CUR_LIMIT": "3"},
        "unset": ["MASTER", "SLAVE", "REMOTE_DUMMY", "REMOTE_ADC"],
    },
    "gen2-idle": {
        "firmware": "gen2",
        "menu": False,
        "title": N_("Split board, first flash: holds the power, motor always off (REMOTE_UART with nothing "
                   "connected) — checks the power latch, button, LEDs, battery voltage"),
        "wiring": N_("Nothing: no handles, no second board. The board must stay on after the button is released "
                    "and turn off with a long press."),
        "set": {"SINGLE": "", "REMOTE_UART": ""},
        "unset": ["MASTER", "SLAVE", "REMOTE_DUMMY", "REMOTE_ADC"],
    },
}

# Quick command line options -> define
QUICK = {
    "cells": ("BAT_CELLS", int),          # battery cells (10S = 36 V)
    "imax": ("I_MOT_MAX", int),           # motor current, A
    "nmax": ("N_MOT_MAX", int),           # speed, rpm
    "mode": ("CTRL_MOD_REQ", {"vlt": "VLT_MODE", "trq": "TRQ_MODE", "spd": "SPD_MODE"}),
}

# Boards are described in boards/*.toml (hf/boards.py).
