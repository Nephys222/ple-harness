"""Domain-specific engineering checks: cross-document traps, electrical/thermal solvers, and 3D MEP AABB clash checks."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re
from typing import Any, Sequence

# Section 8: Cross-document traps (NOAA ambient, 2D Neher-McGrath duct bank, radial VD tree, A-602 headroom)
def ambient_derating_factor_75c(ambient_c: float) -> float:
    if ambient_c >= 75.0:
        return 0.0
    if ambient_c <= 30.0:
        return 1.0
    return math.sqrt((75.0 - ambient_c) / 45.0)


def scan_cross_document_traps(documents: dict[str, str], min_headroom_mm: float = 2600.0) -> dict[str, Any]:
    outdoor_c, rooftop_c, earth_c = 30.0, 30.0, 20.0
    gov_rho, sup_rho = None, None
    gov_el, sup_el = None, None
    sprinkler_z, sprinkler_buf = None, None

    for doc_id, text in documents.items():
        sup = any(tok in f"{doc_id} {text}".lower() for tok in ("superseded", "preliminary", "draft", "rev2", "rev 2"))
        m_out = re.search(r"(\d+(?:\.\d+)?)\s*C\s+outdoor", text, re.IGNORECASE)
        if m_out and not sup:
            outdoor_c = max(outdoor_c, float(m_out.group(1)))
        m_roof = re.search(r"(\d+(?:\.\d+)?)\s*C\s+roof", text, re.IGNORECASE)
        if m_roof and not sup:
            rooftop_c = max(rooftop_c, float(m_roof.group(1)))
        m_earth = re.search(r"(\d+(?:\.\d+)?)\s*C\s+earth", text, re.IGNORECASE)
        if m_earth and not sup:
            earth_c = float(m_earth.group(1))
        for m_rho in re.finditer(
            r"(?:rho|backfill|clay)[^.\n=]{0,30}?[=:]?\s*(\d+(?:\.\d+)?)\s*K\s*[*·-]?\s*m\s*/\s*W|native\s+(\d+(?:\.\d+)?)\s*K\s*[*·-]?\s*m\s*/\s*W",
            text,
            re.IGNORECASE,
        ):
            val = float(m_rho.group(1) or m_rho.group(2))
            pre = text[max(0, m_rho.start() - 20) : m_rho.start()].lower()
            if sup or "native" in m_rho.group(0).lower() or "supersedes" in pre:
                sup_rho = val
            else:
                gov_rho = val
        for m_el in re.finditer(r"El\.\s*(\d+(?:\.\d+)?)\s*ft", text, re.IGNORECASE):
            val = float(m_el.group(1))
            pre = text[max(0, m_el.start() - 22) : m_el.start()].lower()
            if sup or "vs" in pre or "assumed" in pre:
                sup_el = val
            else:
                gov_el = val
        m_spk = re.search(r"sprinklers?\s+(?:at|@)\s*\+?(\d+(?:\.\d+)?)\s*mm", text, re.IGNORECASE)
        if m_spk:
            sprinkler_z = float(m_spk.group(1))
        m_buf = re.search(r"(\d+(?:\.\d+)?)\s*mm\s+clearance", text, re.IGNORECASE)
        if m_buf:
            sprinkler_buf = float(m_buf.group(1))

    max_oh = (sprinkler_z - sprinkler_buf) if (sprinkler_z and sprinkler_buf) else None
    clash = round(min_headroom_mm - max_oh, 2) if (max_oh is not None and max_oh < min_headroom_mm) else 0.0
    return {
        "outdoor_c": outdoor_c,
        "rooftop_c": rooftop_c,
        "earth_c": earth_c,
        "outdoor_derate": round(ambient_derating_factor_75c(outdoor_c), 4),
        "rooftop_derate": round(ambient_derating_factor_75c(rooftop_c), 4),
        "governing_rho": gov_rho,
        "superseded_rho": sup_rho,
        "governing_footing_el_ft": gov_el,
        "superseded_footing_el_ft": sup_el,
        "max_overhead_mm": max_oh,
        "overhead_clash_mm": clash,
        "mep_zone": "underfloor_void" if clash > 0 else "overhead_zone",
    }


def solve_neher_mcgrath_ductbank(
    duct_assignments: dict[str, tuple[str, float, float, float]],
    rho_soil: float = 0.60,
    t_earth_c: float = 27.45,
) -> dict[str, Any]:
    coords = {f"D{idx + 1}": ((idx % 4) * 0.19, 1.05 + (idx // 4) * 0.19) for idx in range(12)}
    q_wm = {
        d: 3.0 * (i_set**2) * ((r_kft / 1000.0) * 3.28084)
        for d, (_, i_set, r_kft, _) in duct_assignments.items()
    }
    temps, ckt_amps = {}, {}
    for d_i, (cid, i_set, _, amp75) in duct_assignments.items():
        xi, yi = coords[d_i]
        r_self = (rho_soil / (2.0 * math.pi)) * math.log((2.0 * yi) / (0.115 / 2.0))
        dt_s = q_wm[d_i] * (0.22 + r_self)
        dt_m = sum(
            q_j
            * (rho_soil / (2.0 * math.pi))
            * math.log(
                math.hypot(xi - coords[d_j][0], yi + coords[d_j][1])
                / math.hypot(xi - coords[d_j][0], yi - coords[d_j][1])
            )
            for d_j, q_j in q_wm.items()
            if d_j != d_i
        )
        tc = t_earth_c + dt_s + dt_m
        amp_d = min(amp75, i_set * math.sqrt(max(0.0, 75.0 - t_earth_c) / max(dt_s + dt_m, 1e-6)))
        temps[d_i] = round(tc, 2)
        ckt_amps.setdefault(cid, []).append(amp_d)
    derated = {cid: round(min(v) * len(v), 1) for cid, v in ckt_amps.items()}
    return {"max_temp_c": max(temps.values()), "circuit_amps": derated, "temps": temps}


def seg_vdrop_pct(vd_load_a: float, len_ft: float, sets: int, r_kft: float, x_kft: float, pf: float = 0.90) -> float:
    z_eff = r_kft * pf + x_kft * math.sqrt(1.0 - pf * pf)
    return round((math.sqrt(3.0) * (vd_load_a / sets) * (len_ft / 1000.0) * z_eff / 480.0) * 100.0, 3)


@dataclass(frozen=True)
class TrayAABB:
    name: str
    service: str
    xmin: float
    ymin: float
    zmin: float
    xmax: float
    ymax: float
    zmax: float

def box_gaps_m(a: TrayAABB, b: TrayAABB) -> tuple[float, float, float]:
    gx = max(0.0, a.xmin - b.xmax, b.xmin - a.xmax)
    gy = max(0.0, a.ymin - b.ymax, b.ymin - a.ymax)
    gz = max(0.0, a.zmin - b.zmax, b.zmin - a.zmax)
    return gx, gy, gz

def penetration_m(a: TrayAABB, b: TrayAABB) -> float:
    ox = min(a.xmax, b.xmax) - max(a.xmin, b.xmin)
    oy = min(a.ymax, b.ymax) - max(a.ymin, b.ymin)
    oz = min(a.zmax, b.zmax) - max(a.zmin, b.zmin)
    return max(0.0, min(ox, oy, oz)) if (ox > 0.0 and oy > 0.0 and oz > 0.0) else 0.0


def check_mep_tray_clashes(
    trays: Sequence[TrayAABB],
    *,
    min_penetration_m: float = 0.002,
    same_service_only: bool = False,
) -> dict[str, object]:
    """Check all pairs of 3D MEP tray AABBs for penetrations exceeding min_penetration_m."""
    clashes: list[dict[str, object]] = []
    for i in range(len(trays)):
        a = trays[i]
        for j in range(i + 1, len(trays)):
            b = trays[j]
            if same_service_only and a.service != b.service:
                continue
            pen = penetration_m(a, b)
            if pen > min_penetration_m:
                clashes.append(
                    {
                        "tray_a": a.name,
                        "tray_b": b.name,
                        "service_a": a.service,
                        "service_b": b.service,
                        "penetration_mm": round(pen * 1000.0, 2),
                    }
                )
    return {"clash_count": len(clashes), "clashes": clashes}


AUTHORITY_RANK: dict[str, int] = {
    "Preliminary": 10,
    "Permit": 20,
    "Bid": 30,
    "IFC": 40,
    "Field_Directive": 50,
    "RFI_Response": 60,
    "Addendum": 70,
    "AHJ_Letter": 80,
}

_SI_PATTERN = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:kPa|MPa|GPa|Pa|mm4|m4|mm2|m2|mm|cm|kN/m|N/m|kN|kW|MW|L/s|m3/s|m/s)\b"
)
_IMP_PATTERN = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:psf|psi|ksi|kips|kip|lbf|plf|klf|in4|ft2|in2|ft|in|BTU|CFM|mph)\b"
)
_DUAL_PAREN_RE = re.compile(r"\([^)]*\)")
_PLACEHOLDER_RE = re.compile(r"\b(?:TODO|TBD|FIXME|XXX|PLACEHOLDER)\b|\?\?\?", re.IGNORECASE)


@dataclass(frozen=True)
class ClauseSpec:
    """Single contractual or technical clause parsed from project documents."""

    doc_id: str
    authority: str
    revision_date: str
    value: Any
    topic: str = "default"
    locator: str = ""


def resolve_authority(clauses: Sequence[ClauseSpec]) -> ClauseSpec:
    """Return the governing clause by authority rank, breaking ties by latest revision_date."""
    if not clauses:
        raise ValueError("clauses must be non-empty")
    return max(clauses, key=lambda c: (AUTHORITY_RANK.get(c.authority, 0), c.revision_date))


def audit_supersession_conflicts(
    clauses: Sequence[ClauseSpec],
    selected_by_topic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Group clauses by topic, resolve governing specs, and flag stale cited values."""
    grouped: dict[str, list[ClauseSpec]] = {}
    for clause in clauses:
        grouped.setdefault(clause.topic, []).append(clause)

    governing: dict[str, ClauseSpec] = {}
    conflicts: list[str] = []
    for topic, items in grouped.items():
        winner = resolve_authority(items)
        governing[topic] = winner
        superseded = [c for c in items if c != winner and c.value != winner.value]
        if selected_by_topic and topic in selected_by_topic:
            chosen = selected_by_topic[topic]
            if chosen != winner.value:
                conflicts.append(
                    f"Topic {topic!r}: selected {chosen!r}, overridden by "
                    f"{winner.doc_id} ({winner.authority}, {winner.revision_date}) = {winner.value!r} "
                    f"(superseded {len(superseded)} older clause(s))."
                )
    return {
        "governing": {k: asdict(v) for k, v in governing.items()},
        "conflicts": conflicts,
        "ok": len(conflicts) == 0,
    }


def audit_unit_consistency(text: str, strip_parenthetical_conversions: bool = False) -> dict[str, Any]:
    """Detect mixed SI and Imperial units in the same engineering deliverable or calculation."""
    cleaned = _DUAL_PAREN_RE.sub("", text) if strip_parenthetical_conversions else text
    si_hits = _SI_PATTERN.findall(cleaned)
    imp_hits = _IMP_PATTERN.findall(cleaned)
    return {
        "si_count": len(si_hits),
        "imperial_count": len(imp_hits),
        "mixed_families": bool(si_hits and imp_hits),
        "si_examples": si_hits[:5],
        "imperial_examples": imp_hits[:5],
    }


def audit_final_message(
    text: str,
    require_final_msg: bool = True,
    strip_dual_parens: bool = False,
) -> list[str]:
    """Check deliverable text quality, placeholders, unit homogeneity, and quantitative content."""
    issues: list[str] = []
    if require_final_msg and len(text.strip()) < 80:
        issues.append("Deliverable too short (<80 chars) for final_message.md rubric.")
    if _PLACEHOLDER_RE.search(text):
        issues.append("Unresolved placeholder token (TODO/TBD/FIXME/???) detected.")
    units = audit_unit_consistency(text, strip_parenthetical_conversions=strip_dual_parens)
    if units["mixed_families"]:
        issues.append(f"Mixed SI ({units['si_examples']}) and Imperial ({units['imperial_examples']}) units.")
    if text.strip() and not re.search(r"\d", text):
        issues.append("No quantitative values found in deliverable.")
    return issues
