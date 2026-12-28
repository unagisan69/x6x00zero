"""Capabilities shared by both OpenX6X00 models."""

import json
from pathlib import Path

CATALOG = json.loads(Path(__file__).with_name("radios.json").read_text())
PROFILES = {
    model: dict(
        model=model,
        bands=CATALOG["bands"],
        transmit=False,  # Voice and CW keying
        digital_tx=True,
        rated_power_w=10,
        nr=False,
        tuner=False,
        ft8_data_mode=1,
    )
    for model in CATALOG["models"]
}
RADIO_CHOICES = tuple(PROFILES)
DEFAULT_MODEL = RADIO_CHOICES[0]
DEFAULT_PROFILE = PROFILES[DEFAULT_MODEL]
MIN_HZ, MAX_HZ = 100_000, 55_000_000


def presets(profile, cw=False):
    customary = (
        ("160m", 1_900_000),
        ("80m", 3_750_000),
        ("60m", 5_357_000),
        ("40m", 7_100_000),
        ("30m", 10_125_000),
        ("20m", 14_200_000),
        ("17m", 18_120_000),
        ("15m", 21_200_000),
        ("12m", 24_940_000),
        ("10m", 28_800_000),
        ("6m", 50_125_000),
        ("4m", 70_200_000),
        ("2m", 144_200_000),
        ("70cm", 432_200_000),
        ("23cm", 1_296_200_000),
        ("13cm", 2_400_200_000),
        ("6cm", 5_760_200_000),
        ("3cm", 10_368_200_000),
    )
    if cw:
        cw_hz = {
            "160m": 1825000,
            "80m": 3525000,
            "60m": 5357000,
            "40m": 7025000,
            "30m": 10110000,
            "20m": 14025000,
            "17m": 18080000,
            "15m": 21025000,
            "12m": 24895000,
            "10m": 28025000,
            "6m": 50090000,
            "4m": 70090000,
            "2m": 144050000,
            "70cm": 432050000,
        }
        customary = tuple((name, cw_hz.get(name, hz)) for name, hz in customary)
    ranges = profile["bands"]
    return (
        tuple(
            (name, hz)
            for name, hz in customary
            if any(start <= hz <= end for _, start, end in ranges)
        )
        or customary[:11]
    )
