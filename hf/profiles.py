"""FOC build profiles for different control setups.

Each profile: FOC variant + config.h edits.
  set   — {NAME: value}: lines '#define NAME ...' (commented out too) become
          '#define NAME value'; value "" just enables the flag.
  unset — [NAME, ...]: comment out every '#define NAME'.
title/wiring are translated when shown (N_ marks them for the catalog).
"""

from .i18n import N_

PROFILES = {
    "hovercar": {
        "variant": "VARIANT_HOVERCAR",
        "title": N_("Throttle + brake (hall), reverse by double brake press, braking when the throttle is released"),
        "wiring": N_("Left sideboard cable: brake → PA2 (input 1), throttle → PA3 (input 2), handles powered from 3.3 V (NOT 15 V!)."),
        "set": {},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "hovercar-ebrake": {
        "variant": "VARIANT_HOVERCAR",
        "title": N_("Like hovercar, but torque mode + adjustable electric brake when the throttle is released"),
        "wiring": N_("Same as hovercar."),
        "set": {"CTRL_MOD_REQ": "TRQ_MODE", "ELECTRIC_BRAKE_ENABLE": "",
                "ELECTRIC_BRAKE_MAX": "100", "ELECTRIC_BRAKE_THRES": "120"},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "bench": {
        "variant": "VARIANT_HOVERCAR",
        "title": N_("BENCH: throttle and hall order are set by the spin command via the debugger, handles are ignored. "
                   "Not for riding"),
        "wiring": N_("No handles needed. Wheels in the air, bench PSU with a 1-2 A current limit."),
        "set": {"BENCH_CMD": "", "I_MOT_MAX": "3"},
        "unset": ["SIDEBOARD_SERIAL_USART3", "FEEDBACK_SERIAL_USART3", "DUAL_INPUTS"],
    },
    "throttle-only": {
        "variant": "VARIANT_ADC",
        "title": N_("Single throttle (hall/potentiometer), forward only, braking on release"),
        "wiring": N_("Left sideboard cable: throttle → PA3 (input 2), handle powered from 3.3 V (NOT 15 V!). Input 1 unused."),
        "set": {"PRI_INPUT1": "0, 0, 0, 4095, 0"},
        "unset": [],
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
