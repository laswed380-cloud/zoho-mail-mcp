"""Acceptance rules of two Indian standards, with where each figure comes from.

Concrete cubes: IS 456:2000 clauses 15.2.2, 15.4 and 16.1, Table 8, and Table 11 as amended (the
wording reproduced in CPWD Specifications 2019, Table 5.6 and its notes).
Reinforcement bars: IS 1786:2008 with Amendment No. 1 (November 2012), Tables 1, 2 and 3.

A contract may ask for more than these, and a later amendment may change them: the engineer in
charge decides."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

CUBE_SOURCE = "IS 456:2000, clauses 15.2.2, 15.4 and 16.1, Tables 8 and 11 as amended (as reproduced in CPWD Specifications 2019)"
STEEL_SOURCE = "IS 1786:2008 with Amendment No. 1 (2012), Tables 1, 2 and 3"

D = Decimal

# Concrete ---------------------------------------------------------------------

ASSUMED_SD = {10: D("3.5"), 15: D("3.5"), 20: D("4"), 25: D("4"),
              30: D("5"), 35: D("5"), 40: D("5"), 45: D("5"), 50: D("5")}
LOWEST_JUDGED = 15  # Table 11 starts at M15
SPREAD = D("0.15")  # a cube may differ from the sample's average by this share of it (cl. 15.4)
SMALL_LOT = D("30")  # m3: with less than this and fewer than four samples, the mean must reach fck + 4


def _to_half(value: Decimal) -> Decimal:
    return (value * 2).quantize(D("1"), rounding=ROUND_HALF_UP) / 2


def mean_required(grade: int, sd: Decimal | None = None) -> Decimal:
    """What the mean of four consecutive results must reach: the greater of fck + 0.825 x SD (to the
    nearest 0.5) and fck + 3. With no SD given or assumable, fck + 3 alone."""
    sd = sd if sd is not None else ASSUMED_SD.get(grade)
    floor = D(grade + 3)
    return floor if sd is None else max(_to_half(D(grade) + D("0.825") * sd), floor)


def individual_required(grade: int) -> Decimal:
    return D(grade - 3)


def samples_required(volume: Decimal) -> int:
    """Samples to be taken from a quantity of concrete of one grade, in m3 (cl. 15.2.2)."""
    if volume <= 0:
        return 0
    for limit, count in ((5, 1), (15, 2), (30, 3), (50, 4)):
        if volume <= limit:
            return count
    return 4 + int(((volume - 50) / 50).to_integral_value(rounding=ROUND_CEILING))


def spread_ok(values: list[Decimal]) -> tuple[bool, Decimal]:
    """(every cube is within 15% of the average, the average)."""
    mean = sum(values, D(0)) / len(values)
    return all(abs(v - mean) <= SPREAD * mean for v in values), mean


# Reinforcement ----------------------------------------------------------------


@dataclass(frozen=True)
class Steel:
    proof_min: int  # 0.2 percent proof stress or yield stress, N/mm2
    proof_max: int | None
    ratio_min: Decimal  # tensile strength / proof stress
    tensile_min: int | None
    elongation_min: Decimal  # percent
    uniform_min: int | None  # total elongation at maximum force, percent: tested where the purchaser asks


STEEL = {
    "Fe415": Steel(415, None, D("1.10"), 485, D("14.5"), None),
    "Fe415D": Steel(415, None, D("1.12"), 500, D("18"), 5),
    "Fe415S": Steel(415, 540, D("1.25"), None, D("20"), 10),
    "Fe500": Steel(500, None, D("1.08"), 545, D("12"), None),
    "Fe500D": Steel(500, None, D("1.10"), 565, D("16"), 5),
    "Fe500S": Steel(500, 625, D("1.25"), None, D("18"), 8),
    "Fe550": Steel(550, None, D("1.06"), 585, D("10"), None),
    "Fe550D": Steel(550, None, D("1.08"), 600, D("14.5"), 5),
    "Fe600": Steel(600, None, D("1.06"), 660, D("10"), None),
}

MASS_PER_METRE = {4: D("0.099"), 5: D("0.154"), 6: D("0.222"), 8: D("0.395"), 10: D("0.617"), 12: D("0.888"),
                  16: D("1.58"), 20: D("2.47"), 25: D("3.85"), 28: D("4.83"), 32: D("6.31"), 36: D("7.99"),
                  40: D("9.86"), 45: D("12.49"), 50: D("15.42")}


def mass_tolerance(dia: int) -> tuple[Decimal, Decimal]:
    """(percent a batch may differ from the nominal mass either way, percent one sample may fall short)."""
    if dia <= 10:
        return D(7), D(8)
    if dia <= 16:
        return D(5), D(6)
    return D(3), D(4)
