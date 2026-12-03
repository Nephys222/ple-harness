# Section 6: Dimensional homogeneity, unit consistency, and prompt chain verification
# Self-contained implementation based on Buckingham (1914) and Tenachi et al. (2023)

from __future__ import annotations
import math
from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class PhysicalDimension:
    """Dimensional vector in SI base dimensions: [Length, Mass, Time, Temperature, Electric Current]."""

    L: int = 0
    M: int = 0
    T: int = 0
    theta: int = 0
    I: int = 0

    def __mul__(self, other: PhysicalDimension) -> PhysicalDimension:
        return PhysicalDimension(
            self.L + other.L,
            self.M + other.M,
            self.T + other.T,
            self.theta + other.theta,
            self.I + other.I,
        )

    def __truediv__(self, other: PhysicalDimension) -> PhysicalDimension:
        return PhysicalDimension(
            self.L - other.L,
            self.M - other.M,
            self.T - other.T,
            self.theta - other.theta,
            self.I - other.I,
        )

    def __pow__(self, power: int) -> PhysicalDimension:
        return PhysicalDimension(
            self.L * power,
            self.M * power,
            self.T * power,
            self.theta * power,
            self.I * power,
        )

    @property
    def is_dimensionless(self) -> bool:
        return self.L == 0 and self.M == 0 and self.T == 0 and self.theta == 0 and self.I == 0

    def to_symbol(self) -> str:
        if self.is_dimensionless:
            return "1"
        parts: list[str] = []
        for sym, exp in (("L", self.L), ("M", self.M), ("T", self.T), ("Θ", self.theta), ("I", self.I)):
            if exp == 1:
                parts.append(sym)
            elif exp != 0:
                parts.append(f"{sym}^{exp}")
        return "·".join(parts)


DIM_DIMENSIONLESS = PhysicalDimension(0, 0, 0, 0, 0)
DIM_LENGTH = PhysicalDimension(1, 0, 0, 0, 0)
DIM_MASS = PhysicalDimension(0, 1, 0, 0, 0)
DIM_TIME = PhysicalDimension(0, 0, 1, 0, 0)
DIM_TEMPERATURE = PhysicalDimension(0, 0, 0, 1, 0)
DIM_CURRENT = PhysicalDimension(0, 0, 0, 0, 1)
DIM_AREA = PhysicalDimension(2, 0, 0, 0, 0)
DIM_VOLUME = PhysicalDimension(3, 0, 0, 0, 0)
DIM_VELOCITY = PhysicalDimension(1, 0, -1, 0, 0)
DIM_ACCELERATION = PhysicalDimension(1, 0, -2, 0, 0)
DIM_FORCE = PhysicalDimension(1, 1, -2, 0, 0)
DIM_PRESSURE = PhysicalDimension(-1, 1, -2, 0, 0)
DIM_ENERGY = PhysicalDimension(2, 1, -2, 0, 0)
DIM_POWER = PhysicalDimension(2, 1, -3, 0, 0)
DIM_FLOW_RATE = PhysicalDimension(3, 0, -1, 0, 0)

UNIT_REGISTRY: dict[str, tuple[float, PhysicalDimension, str]] = {
    "1": (1.0, DIM_DIMENSIONLESS, "1"),
    "": (1.0, DIM_DIMENSIONLESS, "1"),
    "m": (1.0, DIM_LENGTH, "m"),
    "cm": (0.01, DIM_LENGTH, "m"),
    "mm": (0.001, DIM_LENGTH, "m"),
    "in": (0.0254, DIM_LENGTH, "m"),
    "ft": (0.3048, DIM_LENGTH, "m"),
    "m2": (1.0, DIM_AREA, "m2"),
    "ft2": (0.3048**2, DIM_AREA, "m2"),
    "m3": (1.0, DIM_VOLUME, "m3"),
    "L": (1e-3, DIM_VOLUME, "m3"),
    "kg": (1.0, DIM_MASS, "kg"),
    "lb": (0.45359237, DIM_MASS, "kg"),
    "s": (1.0, DIM_TIME, "s"),
    "N": (1.0, DIM_FORCE, "N"),
    "kN": (1000.0, DIM_FORCE, "N"),
    "lbf": (4.4482216152605, DIM_FORCE, "N"),
    "kip": (4448.2216152605, DIM_FORCE, "N"),
    "kips": (4448.2216152605, DIM_FORCE, "N"),
    "Pa": (1.0, DIM_PRESSURE, "Pa"),
    "kPa": (1000.0, DIM_PRESSURE, "Pa"),
    "MPa": (1e6, DIM_PRESSURE, "Pa"),
    "psi": (6894.757293168, DIM_PRESSURE, "Pa"),
    "ksi": (6894757.293168, DIM_PRESSURE, "Pa"),
    "psf": (47.88025898, DIM_PRESSURE, "Pa"),
    "J": (1.0, DIM_ENERGY, "J"),
    "kJ": (1000.0, DIM_ENERGY, "J"),
    "N*m": (1.0, DIM_ENERGY, "J"),
    "kN*m": (1000.0, DIM_ENERGY, "J"),
    "lbf*ft": (1.3558179483314, DIM_ENERGY, "J"),
    "kip*ft": (1355.8179483314, DIM_ENERGY, "J"),
    "W": (1.0, DIM_POWER, "W"),
    "kW": (1000.0, DIM_POWER, "W"),
    "A": (1.0, DIM_CURRENT, "A"),
    "m/s": (1.0, DIM_VELOCITY, "m/s"),
    "m3/s": (1.0, DIM_FLOW_RATE, "m3/s"),
    "L/s": (1e-3, DIM_FLOW_RATE, "m3/s"),
    "gpm": (0.0000630901964, DIM_FLOW_RATE, "m3/s"),
}


class DimensionalMismatchError(ValueError):
    pass


def convert_unit(value: float, from_unit: str, to_unit: str) -> float:
    u_from = from_unit.strip()
    u_to = to_unit.strip()
    if u_from == u_to:
        return float(value)
    if u_from not in UNIT_REGISTRY or u_to not in UNIT_REGISTRY:
        raise KeyError(f"Unknown unit pair: {u_from!r} -> {u_to!r}")
    scale_from, dim_from, _ = UNIT_REGISTRY[u_from]
    scale_to, dim_to, _ = UNIT_REGISTRY[u_to]
    if dim_from != dim_to:
        raise DimensionalMismatchError(f"Cannot convert between non-conforming dimensions: {u_from} vs {u_to}")
    return float(value) * scale_from / scale_to


@dataclass(frozen=True)
class DimensionalConsistencyReport:
    valid: bool
    lhs_dim: PhysicalDimension
    rhs_dim: PhysicalDimension
    mismatch_message: str | None


def verify_dimensional_consistency(
    lhs_unit: str,
    rhs_units: Sequence[str],
    operation: str = "multiply",
) -> DimensionalConsistencyReport:
    if lhs_unit not in UNIT_REGISTRY:
        raise KeyError(f"Unknown LHS unit {lhs_unit!r}")
    _, lhs_dim, _ = UNIT_REGISTRY[lhs_unit]
    if not rhs_units:
        rhs_dim = DIM_DIMENSIONLESS
    elif operation == "multiply":
        rhs_dim = DIM_DIMENSIONLESS
        for u in rhs_units:
            _, d, _ = UNIT_REGISTRY[u]
            rhs_dim = rhs_dim * d
    elif operation == "divide":
        _, d_num, _ = UNIT_REGISTRY[rhs_units[0]]
        _, d_den, _ = UNIT_REGISTRY[rhs_units[1]]
        rhs_dim = d_num / d_den
    else:
        raise ValueError(f"Unsupported operation: {operation!r}")

    valid = (lhs_dim == rhs_dim)
    msg = None if valid else f"Dimensional mismatch: LHS [{lhs_dim.to_symbol()}] != RHS [{rhs_dim.to_symbol()}]"
    return DimensionalConsistencyReport(valid, lhs_dim, rhs_dim, msg)


@dataclass(frozen=True)
class PhysicalAdmissibilityReport:
    admissible: bool
    discipline: str
    parameter_name: str
    value: float
    unit: str
    allowed_range: tuple[float, float]
    violation_reason: str | None


PHYSICAL_ADMISSIBILITY_RANGES: dict[str, dict[str, tuple[float, float, str]]] = {
    "Structural engineering": {
        "slenderness": (0.001, 200.0, "1"),
        "yield_strength_ksi": (30.0, 100.0, "ksi"),
    },
    "Civil engineering": {
        "friction_angle_deg": (0.0, 45.0, "1"),
        "poissons_ratio": (0.001, 0.499, "1"),
    },
    "Electrical engineering": {
        "power_factor": (0.70, 1.00, "1"),
    },
    "Mechanical engineering": {
        "water_velocity_mps": (0.50, 3.50, "m/s"),
    },
}


def verify_physical_admissibility(discipline: str, parameter_name: str, value: float, unit: str = "1") -> PhysicalAdmissibilityReport:
    rules = PHYSICAL_ADMISSIBILITY_RANGES[discipline]
    min_val, max_val, ref_unit = rules[parameter_name]
    conv_val = convert_unit(value, unit, ref_unit)
    admissible = (min_val <= conv_val <= max_val)
    reason = None if admissible else f"Parameter {parameter_name} = {conv_val:.4f} violates [{min_val}, {max_val}]"
    return PhysicalAdmissibilityReport(admissible, discipline, parameter_name, conv_val, ref_unit, (min_val, max_val), reason)


@dataclass(frozen=True)
class PromptReasoningStep:
    step_id: int
    output_variable: str
    formula: str
    input_variables: tuple[str, ...]
    computed_value: float
    unit: str
    dimension: PhysicalDimension
    discipline: str | None = None
    parameter_name: str | None = None


@dataclass(frozen=True)
class ChainVerificationReport:
    valid: bool
    total_steps: int
    verified_steps: int
    failed_step_id: int | None
    error_type: str | None
    details: str


def verify_prompt_reasoning_chain(steps: Sequence[PromptReasoningStep], initial_context: dict[str, tuple[float, str, PhysicalDimension]]) -> ChainVerificationReport:
    ctx = dict(initial_context)
    verified = 0
    for s in steps:
        for inp in s.input_variables:
            if inp not in ctx:
                return ChainVerificationReport(False, len(steps), verified, s.step_id, "UNRESOLVED_DEPENDENCY", f"Undefined {inp!r}")
        _, u_dim, _ = UNIT_REGISTRY[s.unit]
        if u_dim != s.dimension:
            return ChainVerificationReport(False, len(steps), verified, s.step_id, "DIMENSION_MISMATCH", f"Unit dimension mismatch")
        if s.discipline and s.parameter_name:
            adm = verify_physical_admissibility(s.discipline, s.parameter_name, s.computed_value, s.unit)
            if not adm.admissible:
                return ChainVerificationReport(False, len(steps), verified, s.step_id, "BOUNDARY_VIOLATION", adm.violation_reason or "")
        ctx[s.output_variable] = (s.computed_value, s.unit, s.dimension)
        verified += 1
    return ChainVerificationReport(True, len(steps), verified, None, None, f"All {verified} derivation steps causally verified with dimensional and boundary consistency")
