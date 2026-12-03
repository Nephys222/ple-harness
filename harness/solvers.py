"""Closed-form deterministic engineering calculators across Structural, Electrical, Mechanical, and Civil."""

from __future__ import annotations

import math
from typing import Any

from harness.engineering import ambient_derating_factor_75c


class StructuralBeamSolver:
    """AISC 360 LRFD check for compact, laterally braced wide-flange beams (simply supported, uniform load)."""

    def __init__(self, Fy_ksi: float = 50.0, E_ksi: float = 29000.0) -> None:
        self.Fy = Fy_ksi
        self.E = E_ksi
        self.phi_b = 0.90
        self.phi_v = 0.90

    def evaluate_w_beam(
        self,
        span_ft: float,
        w_dead_klf: float,
        w_live_klf: float,
        Zx_in3: float,
        Ix_in4: float,
        d_in: float,
        tw_in: float,
    ) -> dict[str, Any]:
        """Evaluate 1.2D + 1.6L moment, shear, and L/360 live-load deflection ratios."""
        w_u = 1.2 * w_dead_klf + 1.6 * w_live_klf
        L_in = span_ft * 12.0

        Mu_kip_in = (w_u * span_ft**2 / 8.0) * 12.0
        phi_Mn_kip_in = self.phi_b * self.Fy * Zx_in3
        moment_ratio = Mu_kip_in / phi_Mn_kip_in

        Vu_kips = w_u * span_ft / 2.0
        Aw = d_in * tw_in
        Cv = 1.0
        phi_Vn_kips = self.phi_v * 0.6 * self.Fy * Aw * Cv
        shear_ratio = Vu_kips / phi_Vn_kips

        delta_live_in = (5.0 * (w_live_klf / 12.0) * (L_in**4)) / (384.0 * self.E * Ix_in4)
        delta_limit_in = L_in / 360.0
        deflection_ratio = delta_live_in / delta_limit_in

        is_compliant = (moment_ratio <= 1.0) and (shear_ratio <= 1.0) and (deflection_ratio <= 1.0)
        return {
            "moment_ratio": round(moment_ratio, 6),
            "shear_ratio": round(shear_ratio, 6),
            "deflection_ratio": round(deflection_ratio, 6),
            "is_compliant": is_compliant,
            "max_dcr": round(max(moment_ratio, shear_ratio, deflection_ratio), 6),
        }


class ElectricalFeederSolver:
    """NEC 75C copper feeder sizing, continuous ambient derating, conduit fill, and 3% voltage-drop check."""

    COPPER_AMPACITY_75C: dict[str, int] = {
        "14": 20, "12": 25, "10": 35, "8": 50, "6": 65, "4": 85, "3": 100,
        "2": 115, "1": 130, "1/0": 150, "2/0": 175, "3/0": 200, "4/0": 230,
        "250": 255, "300": 285, "350": 310, "400": 335, "500": 380, "600": 420,
    }

    CONDUCTOR_CMIL: dict[str, int] = {
        "14": 4110, "12": 6530, "10": 10380, "8": 16510, "6": 26240, "4": 41740,
        "3": 52620, "2": 66360, "1": 83690, "1/0": 105600, "2/0": 133100,
        "3/0": 167800, "4/0": 211600, "250": 250000, "300": 300000, "350": 350000,
        "400": 400000, "500": 500000, "600": 600000,
    }

    def evaluate_feeder(
        self,
        load_kVA: float,
        voltage_LL: float,
        length_ft: float,
        gauge: str,
        power_factor: float = 0.90,
        ambient_temp_C: float = 35.0,
        conduit_conductors: int = 3,
    ) -> dict[str, Any]:
        """Evaluate 3-phase copper feeder ampacity (1.25x continuous) and DC-approx K=12.9 voltage drop."""
        if gauge not in self.COPPER_AMPACITY_75C:
            raise ValueError(f"Unsupported gauge {gauge!r}; choose from {list(self.COPPER_AMPACITY_75C)}")
        I_fl = (load_kVA * 1000.0) / (math.sqrt(3.0) * voltage_LL)
        I_min_req = 1.25 * I_fl

        temp_factor = ambient_derating_factor_75c(ambient_temp_C)
        fill_factor = 1.0 if conduit_conductors <= 3 else (0.8 if conduit_conductors <= 6 else 0.7)

        base_ampacity = self.COPPER_AMPACITY_75C[gauge]
        allowable_ampacity = base_ampacity * temp_factor * fill_factor
        ampacity_ratio = I_min_req / max(allowable_ampacity, 1e-9)

        cmil = self.CONDUCTOR_CMIL[gauge]
        K_factor = 12.9
        delta_V = (math.sqrt(3.0) * K_factor * I_fl * length_ft * power_factor) / cmil
        percent_vd = (delta_V / voltage_LL) * 100.0
        vd_ratio = percent_vd / 3.0

        is_compliant = (ampacity_ratio <= 1.0) and (vd_ratio <= 1.0)
        return {
            "design_current_A": round(I_fl, 3),
            "temp_factor": round(temp_factor, 4),
            "fill_factor": fill_factor,
            "allowable_ampacity_A": round(allowable_ampacity, 2),
            "ampacity_ratio": round(ampacity_ratio, 6),
            "percent_vd": round(percent_vd, 4),
            "vd_ratio": round(vd_ratio, 6),
            "is_compliant": is_compliant,
        }


class MechanicalHydraulicSolver:
    """Swamee-Jain Darcy-Weisbach chilled/condenser water loop head-loss and 25-year LCC calculator."""

    def __init__(self, discount_rate: float = 0.05, elec_rate_kwh: float = 0.12) -> None:
        self.r = discount_rate
        self.rate_kwh = elec_rate_kwh

    def evaluate_loop_lcc(
        self,
        flow_gpm: float,
        length_ft: float,
        pipe_id_in: float,
        roughness_in: float = 0.0018,
        op_hours_yr: float = 6000.0,
        pump_eff: float = 0.78,
        motor_eff: float = 0.92,
        capital_cost: float = 45000.0,
    ) -> dict[str, Any]:
        """Compute pipe velocity, friction head loss, pump kW, and 25-year present-value LCC."""
        Q_cfs = flow_gpm * 0.002228
        D_ft = pipe_id_in / 12.0
        area = math.pi * (D_ft**2) / 4.0
        v_fps = Q_cfs / area

        nu_water = 1.0e-5
        Re = (v_fps * D_ft) / nu_water

        rel_rough = roughness_in / pipe_id_in
        f = 0.25 / (math.log10(rel_rough / 3.7 + 5.74 / (Re**0.9))) ** 2

        hf_ft = f * (length_ft / D_ft) * (v_fps**2) / (2.0 * 32.174)
        hyd_hp = (flow_gpm * hf_ft * 8.34) / 33000.0
        elec_kw = (hyd_hp * 0.7457) / (pump_eff * motor_eff)

        annual_energy_cost = elec_kw * op_hours_yr * self.rate_kwh
        annual_maint_cost = capital_cost * 0.03

        pv_factor = sum(1.0 / ((1.0 + self.r) ** t) for t in range(1, 26))
        lifetime_operating_cost = (annual_energy_cost + annual_maint_cost) * pv_factor
        total_lcc = capital_cost + lifetime_operating_cost

        velocity_compliant = (v_fps >= 3.0) and (v_fps <= 10.0)
        return {
            "velocity_fps": round(v_fps, 4),
            "reynolds": round(Re, 1),
            "friction_factor": round(f, 6),
            "head_loss_ft": round(hf_ft, 3),
            "electrical_power_kw": round(elec_kw, 3),
            "annual_energy_cost": round(annual_energy_cost, 2),
            "total_25yr_lcc": round(total_lcc, 2),
            "is_compliant": velocity_compliant,
        }


class CivilEarthworkSolver:
    """Site cut/fill earthwork balance and wetland setback check."""

    def evaluate_earthwork_balance(
        self,
        cut_vol_cy: float,
        fill_vol_cy: float,
        shrink_factor: float = 0.88,
        max_import_export_pct: float = 5.0,
    ) -> dict[str, Any]:
        """Compare available cut volume against shrinkage-adjusted fill demand."""
        net_fill_req_cy = fill_vol_cy / shrink_factor
        balance_delta_cy = abs(cut_vol_cy - net_fill_req_cy)
        total_volume = (cut_vol_cy + net_fill_req_cy) / 2.0
        mismatch_pct = (balance_delta_cy / max(total_volume, 1e-9)) * 100.0
        return {
            "net_fill_req_cy": round(net_fill_req_cy, 2),
            "mismatch_pct": round(mismatch_pct, 4),
            "balance_delta_cy": round(balance_delta_cy, 2),
            "is_compliant": mismatch_pct <= max_import_export_pct,
        }

    def verify_wetland_buffer(self, min_distance_ft: float, required_buffer_ft: float = 100.0) -> bool:
        return min_distance_ft >= required_buffer_ft


def calculate_asce7_wind_pressure(
    V_mph: float,
    z_ft: float,
    Kd: float = 0.85,
    Kzt: float = 1.0,
    Ke: float = 1.0,
) -> dict[str, Any]:
    """ASCE 7-16 Section 26.10 velocity pressure q_z for Exposure C."""
    Kz = 0.85 if z_ft <= 15.0 else (0.98 if z_ft <= 30.0 else 2.01 * (z_ft / 900.0) ** (2.0 / 9.5))
    qz_psf = 0.00256 * Kz * Kzt * Kd * Ke * (V_mph**2)
    return {
        "Kz": round(Kz, 4),
        "qz_psf": round(qz_psf, 3),
        "V_mph": V_mph,
        "z_ft": z_ft,
    }


def calculate_terzaghi_consolidation(
    H0_ft: float,
    e0: float,
    sigma_v0_psf: float,
    delta_sigma_psf: float,
    sigma_p_psf: float,
    Cc: float = 0.35,
    Cr: float = 0.05,
) -> dict[str, Any]:
    """Terzaghi 1D primary consolidation settlement for NC and piecewise OC clay layers."""
    sigma_final = sigma_v0_psf + delta_sigma_psf
    if sigma_p_psf <= sigma_v0_psf:
        Sc_ft = (Cc * H0_ft / (1.0 + e0)) * math.log10(sigma_final / sigma_v0_psf)
        state = "NC"
    elif sigma_final <= sigma_p_psf:
        Sc_ft = (Cr * H0_ft / (1.0 + e0)) * math.log10(sigma_final / sigma_v0_psf)
        state = "OC (below sigma_p)"
    else:
        Sc_ft = (H0_ft / (1.0 + e0)) * (
            Cr * math.log10(sigma_p_psf / sigma_v0_psf) + Cc * math.log10(sigma_final / sigma_p_psf)
        )
        state = "OC (Piecewise Cr + Cc)"
    return {
        "H0_ft": H0_ft,
        "Sc_inches": round(Sc_ft * 12.0, 3),
        "state": state,
    }
