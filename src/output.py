from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List
import json

STATUTE_BY_SIGNAL = {
    "excluded_provider": "31 U.S.C. section 3729(a)(1)(A)",
    "billing_outlier": "31 U.S.C. section 3729(a)(1)(A)",
    "rapid_escalation": "31 U.S.C. section 3729(a)(1)(A)",
    "workforce_impossibility": "31 U.S.C. section 3729(a)(1)(B)",
    "shared_official": "31 U.S.C. section 3729(a)(1)(C)",
    "geographic_implausibility": "31 U.S.C. section 3729(a)(1)(G)",
}

CLAIM_TYPE_BY_SIGNAL = {
    "excluded_provider": "Excluded provider appears to continue billing Medicaid after exclusion.",
    "billing_outlier": "Provider billing materially exceeds peer benchmark for taxonomy and state.",
    "rapid_escalation": "Newly enumerated provider shows abnormal early billing growth pattern.",
    "workforce_impossibility": "Monthly claims volume implies impossible clinical throughput.",
    "shared_official": "Multiple NPIs linked to same controlling official suggest coordinated billing network.",
    "geographic_implausibility": "Home-health billing concentration suggests implausible repeated claims patterns.",
}

NEXT_STEPS_BY_SIGNAL = {
    "excluded_provider": [
        "Verify exclusion timeline in LEIE against claim month chronology.",
        "Request claim-level detail and servicing location for post-exclusion claims.",
        "Subpoena payer remittance detail to confirm settlement amounts by claim line.",
    ],
    "billing_outlier": [
        "Obtain peer-adjusted utilization benchmark report for same taxonomy and state.",
        "Request clinical documentation sample for top-dollar HCPCS claims.",
        "Review referral and ownership relationships for abnormal claim concentration.",
    ],
    "rapid_escalation": [
        "Validate onboarding and credentialing timeline against first billed services.",
        "Request month-level chart audits during high-growth periods.",
        "Cross-check rendering provider roster changes during escalation window.",
    ],
    "workforce_impossibility": [
        "Reconstruct operational capacity (staffing schedules vs submitted claim volume).",
        "Request encounter-level timestamps for peak month claims.",
        "Compare claim cadence against plausible treatment duration by HCPCS mix.",
    ],
    "shared_official": [
        "Map corporate relationships among NPIs under the shared official.",
        "Trace bank/payment flows for entities linked to the official.",
        "Review overlapping addresses, tax IDs, and beneficiary overlap across entities.",
    ],
    "geographic_implausibility": [
        "Audit beneficiary-level service logs for flagged home-health HCPCS codes.",
        "Verify visit documentation and practitioner assignment for repeated claims.",
        "Compare claimed visit frequency against patient care plans.",
    ],
}


def _rows(con, sql: str):
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _severity(signal_type: str, evidence: Dict[str, Any]) -> str:
    if signal_type == "excluded_provider":
        return "critical"
    if signal_type == "billing_outlier":
        return "high" if float(evidence.get("ratio_to_peer_median") or 0.0) > 5.0 else "medium"
    if signal_type == "rapid_escalation":
        return "high" if float(evidence.get("peak_rolling_3m_growth_rate_pct") or 0.0) > 500.0 else "medium"
    if signal_type == "workforce_impossibility":
        return "high"
    if signal_type == "shared_official":
        return "high" if float(evidence.get("combined_total_paid") or 0.0) > 5_000_000 else "medium"
    return "medium"


def _provider_name(row: Dict[str, Any]) -> str:
    entity_type = (row.get("entity_type_code") or "").strip()
    org = (row.get("organization_name") or "").strip()
    first = (row.get("provider_first_name") or "").strip()
    last = (row.get("provider_last_name") or "").strip()
    if entity_type == "2" and org:
        return org
    full = (first + " " + last).strip()
    return full or org or "UNKNOWN"


def _fetch_profiles(con, npis: List[str]) -> Dict[str, Dict[str, Any]]:
    if not npis:
        return {}
    in_list = ",".join([f"'{n}'" for n in npis])
    rows = _rows(
        con,
        f"""
        SELECT
          npi,
          entity_type_code,
          organization_name,
          provider_last_name,
          provider_first_name,
          state,
          taxonomy_code,
          enumeration_date,
          total_paid_all_time,
          total_claims_all_time,
          total_unique_beneficiaries_all_time
        FROM provider_enriched
        WHERE npi IN ({in_list})
        """,
    )
    out = {}
    for r in rows:
        out[r["npi"]] = r
    return out


def _primary_signal(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    rank = {"critical": 3, "high": 2, "medium": 1}
    best = None
    best_key = (-1, -1.0)
    for e in events:
        sev = _severity(e["signal_type"], e["evidence"])
        key = (rank[sev], float(e.get("estimated_overpayment_usd") or 0.0))
        if key > best_key:
            best_key = key
            best = e
    return best if best is not None else events[0]


def build_report(con, signal_events: List[Dict[str, Any]], tool_version: str = "0.1.0") -> Dict[str, Any]:
    signal_counts = {
        "excluded_provider": 0,
        "billing_outlier": 0,
        "rapid_escalation": 0,
        "workforce_impossibility": 0,
        "shared_official": 0,
        "geographic_implausibility": 0,
    }

    by_npi: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for ev in signal_events:
        npi = ev.get("npi")
        if not npi:
            continue
        st = ev.get("signal_type")
        if st in signal_counts:
            signal_counts[st] += 1
        by_npi[npi].append(ev)

    profiles = _fetch_profiles(con, list(by_npi.keys()))

    flagged_providers: List[Dict[str, Any]] = []
    for npi, events in by_npi.items():
        profile = profiles.get(npi, {})
        signals_payload = []
        total_overpay = 0.0
        for ev in events:
            sev = _severity(ev["signal_type"], ev["evidence"])
            signals_payload.append(
                {
                    "signal_type": ev["signal_type"],
                    "severity": sev,
                    "evidence": ev["evidence"],
                }
            )
            total_overpay += float(ev.get("estimated_overpayment_usd") or 0.0)

        primary = _primary_signal(events)
        primary_signal = primary["signal_type"]

        flagged_providers.append(
            {
                "npi": npi,
                "provider_name": _provider_name(profile),
                "entity_type": "organization" if (profile.get("entity_type_code") == "2") else "individual",
                "taxonomy_code": profile.get("taxonomy_code") or "UNKNOWN",
                "state": profile.get("state") or "UNKNOWN",
                "enumeration_date": str(profile.get("enumeration_date")) if profile.get("enumeration_date") else "UNKNOWN",
                "total_paid_all_time": float(profile.get("total_paid_all_time") or 0.0),
                "total_claims_all_time": int(round(float(profile.get("total_claims_all_time") or 0.0))),
                "total_unique_beneficiaries_all_time": int(round(float(profile.get("total_unique_beneficiaries_all_time") or 0.0))),
                "signals": signals_payload,
                "estimated_overpayment_usd": round(total_overpay, 2),
                "fca_relevance": {
                    "claim_type": CLAIM_TYPE_BY_SIGNAL[primary_signal],
                    "statute_reference": STATUTE_BY_SIGNAL[primary_signal],
                    "suggested_next_steps": NEXT_STEPS_BY_SIGNAL[primary_signal],
                },
            }
        )

    flagged_providers.sort(key=lambda x: x["estimated_overpayment_usd"], reverse=True)

    total_scanned = int(con.execute("SELECT COUNT(*) FROM provider_all_time").fetchone()[0])

    return {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "tool_version": tool_version,
        "total_providers_scanned": total_scanned,
        "total_providers_flagged": len(flagged_providers),
        "signal_counts": signal_counts,
        "flagged_providers": flagged_providers,
    }


def write_report(report: Dict[str, Any], output_path: str) -> None:
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
