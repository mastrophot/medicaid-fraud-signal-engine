from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List


def _rows(con, sql: str) -> List[Dict[str, Any]]:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def signal_excluded_provider(con) -> List[Dict[str, Any]]:
    rows = _rows(
        con,
        """
        WITH active_claims AS (
          SELECT
            pm.npi,
            pm.claim_month,
            pm.total_paid,
            l.excl_date,
            l.reindate,
            l.excltype
          FROM provider_month_any pm
          JOIN leie_matched l ON pm.npi = l.npi
          WHERE l.npi IS NOT NULL
            AND l.excl_date IS NOT NULL
            AND pm.claim_month >= date_trunc('month', l.excl_date)
            AND (l.reindate IS NULL OR pm.claim_month < date_trunc('month', l.reindate))
        ),
        agg AS (
          SELECT
            npi,
            MIN(excl_date) AS exclusion_date,
            ANY_VALUE(excltype) AS exclusion_type,
            SUM(total_paid) AS paid_after_exclusion
          FROM active_claims
          GROUP BY 1
        )
        SELECT *
        FROM agg
        WHERE paid_after_exclusion > 0
        """,
    )

    out = []
    for r in rows:
        out.append(
            {
                "npi": r["npi"],
                "signal_type": "excluded_provider",
                "estimated_overpayment_usd": float(r["paid_after_exclusion"] or 0.0),
                "evidence": {
                    "exclusion_date": str(r["exclusion_date"]),
                    "exclusion_type": r["exclusion_type"],
                    "total_paid_after_exclusion": float(r["paid_after_exclusion"] or 0.0),
                },
            }
        )
    return out


def signal_billing_outlier(con) -> List[Dict[str, Any]]:
    rows = _rows(
        con,
        """
        WITH base AS (
          SELECT
            npi,
            COALESCE(NULLIF(taxonomy_code, ''), 'UNKNOWN') AS taxonomy,
            COALESCE(NULLIF(state, ''), 'UNKNOWN') AS state,
            total_paid_all_time AS provider_total
          FROM provider_enriched
        ),
        peer AS (
          SELECT
            state,
            taxonomy,
            quantile_cont(provider_total, 0.5) AS peer_median,
            quantile_cont(provider_total, 0.99) AS peer_p99
          FROM base
          GROUP BY 1, 2
        )
        SELECT
          b.npi,
          b.provider_total,
          p.peer_median,
          p.peer_p99,
          CASE WHEN p.peer_median > 0 THEN b.provider_total / p.peer_median ELSE NULL END AS ratio
        FROM base b
        JOIN peer p USING (state, taxonomy)
        WHERE b.provider_total > p.peer_p99
        """,
    )

    out = []
    for r in rows:
        provider_total = float(r["provider_total"] or 0.0)
        peer_p99 = float(r["peer_p99"] or 0.0)
        out.append(
            {
                "npi": r["npi"],
                "signal_type": "billing_outlier",
                "estimated_overpayment_usd": max(provider_total - peer_p99, 0.0),
                "evidence": {
                    "provider_total_paid": provider_total,
                    "peer_median": float(r["peer_median"] or 0.0),
                    "peer_p99": peer_p99,
                    "ratio_to_peer_median": float(r["ratio"] or 0.0),
                },
            }
        )
    return out


def signal_rapid_escalation(con) -> List[Dict[str, Any]]:
    flagged = _rows(
        con,
        """
        WITH first_claim AS (
          SELECT npi, MIN(claim_month) AS first_claim_month
          FROM provider_month_billing
          GROUP BY 1
        ),
        eligible AS (
          SELECT
            fc.npi,
            fc.first_claim_month,
            n.enumeration_date
          FROM first_claim fc
          JOIN nppes_norm n USING (npi)
          WHERE n.enumeration_date IS NOT NULL
            AND n.enumeration_date >= fc.first_claim_month - INTERVAL '24 months'
            AND n.enumeration_date <= fc.first_claim_month
        ),
        series AS (
          SELECT
            pm.npi,
            pm.claim_month,
            pm.total_paid,
            e.enumeration_date,
            e.first_claim_month
          FROM provider_month_billing pm
          JOIN eligible e ON pm.npi = e.npi
          WHERE pm.claim_month >= e.first_claim_month
            AND pm.claim_month < e.first_claim_month + INTERVAL '12 months'
        ),
        growth AS (
          SELECT
            *,
            lag(total_paid) OVER (PARTITION BY npi ORDER BY claim_month) AS prev_paid
          FROM series
        ),
        rates AS (
          SELECT
            *,
            CASE WHEN prev_paid > 0 THEN (total_paid - prev_paid) / prev_paid ELSE NULL END AS growth_rate
          FROM growth
        ),
        rolled AS (
          SELECT
            *,
            avg(growth_rate) OVER (
              PARTITION BY npi
              ORDER BY claim_month
              ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
            ) AS roll3_growth
          FROM rates
        ),
        agg AS (
          SELECT
            npi,
            MIN(enumeration_date) AS enumeration_date,
            MIN(first_claim_month) AS first_claim_month,
            MAX(roll3_growth) AS peak_roll3_growth,
            MAX(CASE WHEN roll3_growth > 2.0 THEN 1 ELSE 0 END) AS has_flag,
            SUM(CASE WHEN growth_rate > 2.0 THEN total_paid ELSE 0 END) AS paid_growth_over_200
          FROM rolled
          GROUP BY 1
        )
        SELECT *
        FROM agg
        WHERE has_flag = 1
        """,
    )

    if not flagged:
        return []

    npis = "','".join([r["npi"] for r in flagged])
    monthly_rows = _rows(
        con,
        f"""
        WITH first_claim AS (
          SELECT npi, MIN(claim_month) AS first_claim_month
          FROM provider_month_billing
          GROUP BY 1
        )
        SELECT
          pm.npi,
          pm.claim_month,
          pm.total_paid
        FROM provider_month_billing pm
        JOIN first_claim fc ON pm.npi = fc.npi
        WHERE pm.npi IN ('{npis}')
          AND pm.claim_month >= fc.first_claim_month
          AND pm.claim_month < fc.first_claim_month + INTERVAL '12 months'
        ORDER BY pm.npi, pm.claim_month
        """,
    )

    monthly_by_npi: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in monthly_rows:
        monthly_by_npi[row["npi"]].append(
            {
                "month": str(row["claim_month"]),
                "total_paid": float(row["total_paid"] or 0.0),
            }
        )

    out = []
    for r in flagged:
        out.append(
            {
                "npi": r["npi"],
                "signal_type": "rapid_escalation",
                "estimated_overpayment_usd": float(r["paid_growth_over_200"] or 0.0),
                "evidence": {
                    "enumeration_date": str(r["enumeration_date"]) if r["enumeration_date"] else "UNKNOWN",
                    "first_claim_month": str(r["first_claim_month"]) if r["first_claim_month"] else "UNKNOWN",
                    "peak_rolling_3m_growth_rate_pct": float(r["peak_roll3_growth"] or 0.0) * 100.0,
                    "monthly_paid_first_12_months": monthly_by_npi.get(r["npi"], []),
                },
            }
        )
    return out


def signal_workforce_impossibility(con) -> List[Dict[str, Any]]:
    rows = _rows(
        con,
        """
        WITH org_month AS (
          SELECT
            pm.npi,
            pm.claim_month,
            pm.total_claims,
            pm.total_paid
          FROM provider_month_billing pm
          JOIN nppes_norm n USING (npi)
          WHERE n.entity_type_code = '2'
        ),
        peak AS (
          SELECT
            *,
            row_number() OVER (PARTITION BY npi ORDER BY total_claims DESC, claim_month) AS rn
          FROM org_month
        )
        SELECT
          npi,
          claim_month AS peak_month,
          total_claims AS peak_month_claims,
          total_paid AS peak_month_total_paid,
          total_claims / (22.0 * 8.0) AS implied_claims_per_provider_hour
        FROM peak
        WHERE rn = 1
          AND total_claims / (22.0 * 8.0) > 6.0
        """,
    )

    out = []
    for r in rows:
        claims = float(r["peak_month_claims"] or 0.0)
        paid = float(r["peak_month_total_paid"] or 0.0)
        unit_paid = (paid / claims) if claims > 0 else 0.0
        estimated = max((claims - (6.0 * 8.0 * 22.0)) * unit_paid, 0.0)
        out.append(
            {
                "npi": r["npi"],
                "signal_type": "workforce_impossibility",
                "estimated_overpayment_usd": estimated,
                "evidence": {
                    "peak_month": str(r["peak_month"]),
                    "peak_month_claims": claims,
                    "peak_month_total_paid": paid,
                    "implied_claims_per_provider_hour": float(r["implied_claims_per_provider_hour"] or 0.0),
                },
            }
        )
    return out


def signal_shared_official(con) -> List[Dict[str, Any]]:
    rows = _rows(
        con,
        """
        WITH officials AS (
          SELECT
            n.auth_official_last_name AS last_name,
            n.auth_official_first_name AS first_name,
            n.npi,
            p.total_paid_all_time AS total_paid
          FROM nppes_norm n
          JOIN provider_all_time p ON p.npi = n.npi
          WHERE n.auth_official_last_name IS NOT NULL
            AND n.auth_official_first_name IS NOT NULL
            AND n.npi IS NOT NULL
        ),
        grouped AS (
          SELECT
            last_name,
            first_name,
            COUNT(DISTINCT npi) AS npi_count,
            SUM(total_paid) AS combined_total_paid
          FROM officials
          GROUP BY 1, 2
          HAVING COUNT(DISTINCT npi) >= 5
             AND SUM(total_paid) > 1000000
        ),
        member_totals AS (
          SELECT
            g.last_name,
            g.first_name,
            o.npi,
            o.total_paid,
            g.npi_count,
            g.combined_total_paid
          FROM grouped g
          JOIN officials o USING (last_name, first_name)
        )
        SELECT
          m.last_name,
          m.first_name,
          m.npi,
          m.total_paid,
          m.npi_count,
          m.combined_total_paid
        FROM member_totals m
        ORDER BY m.combined_total_paid DESC, m.total_paid DESC
        """,
    )

    grouped: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"members": []})
    for r in rows:
        key = f"{r['first_name']} {r['last_name']}"
        grouped[key]["first_name"] = r["first_name"]
        grouped[key]["last_name"] = r["last_name"]
        grouped[key]["combined_total_paid"] = float(r["combined_total_paid"] or 0.0)
        grouped[key]["npi_count"] = int(r["npi_count"] or 0)
        grouped[key]["members"].append({"npi": r["npi"], "total_paid": float(r["total_paid"] or 0.0)})

    out = []
    for key, info in grouped.items():
        for member in info["members"]:
            out.append(
                {
                    "npi": member["npi"],
                    "signal_type": "shared_official",
                    "estimated_overpayment_usd": 0.0,
                    "evidence": {
                        "authorized_official": key,
                        "npi_count": info["npi_count"],
                        "combined_total_paid": info["combined_total_paid"],
                        "npi_totals": info["members"],
                    },
                }
            )
    return out


def signal_geographic_implausibility(con) -> List[Dict[str, Any]]:
    rows = _rows(
        con,
        """
        WITH hh AS (
          SELECT
            BILLING_PROVIDER_NPI_NUM AS npi,
            date_trunc('month', CLAIM_FROM_MONTH)::DATE AS claim_month,
            HCPCS_CODE AS hcpcs_code,
            TOTAL_CLAIMS AS total_claims,
            TOTAL_UNIQUE_BENEFICIARIES AS total_unique_beneficiaries
          FROM medicaid_raw
          WHERE BILLING_PROVIDER_NPI_NUM IS NOT NULL
            AND (
              (HCPCS_CODE BETWEEN 'G0151' AND 'G0162') OR
              (HCPCS_CODE BETWEEN 'G0299' AND 'G0300') OR
              (HCPCS_CODE BETWEEN 'S9122' AND 'S9124') OR
              (HCPCS_CODE BETWEEN 'T1019' AND 'T1022')
            )
        ),
        agg AS (
          SELECT
            npi,
            claim_month,
            SUM(total_claims) AS claims_count,
            SUM(total_unique_beneficiaries) AS unique_beneficiaries,
            list(DISTINCT hcpcs_code) AS flagged_hcpcs_codes
          FROM hh
          WHERE npi IS NOT NULL AND length(npi) = 10
          GROUP BY 1, 2
        ),
        joined AS (
          SELECT
            a.*,
            n.state,
            CASE WHEN a.claims_count > 0 THEN a.unique_beneficiaries / a.claims_count ELSE NULL END AS ub_claim_ratio
          FROM agg a
          LEFT JOIN nppes_norm n USING (npi)
        )
        SELECT *
        FROM joined
        WHERE claims_count > 100
          AND ub_claim_ratio < 0.1
        """,
    )

    out = []
    for r in rows:
        out.append(
            {
                "npi": r["npi"],
                "signal_type": "geographic_implausibility",
                "estimated_overpayment_usd": 0.0,
                "evidence": {
                    "state": r.get("state"),
                    "month": str(r["claim_month"]),
                    "claims_count": float(r["claims_count"] or 0.0),
                    "unique_beneficiaries": float(r["unique_beneficiaries"] or 0.0),
                    "ub_claim_ratio": float(r["ub_claim_ratio"] or 0.0),
                    "flagged_hcpcs_codes": r.get("flagged_hcpcs_codes") or [],
                },
            }
        )
    return out


def collect_signals(con) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    out.extend(signal_excluded_provider(con))
    out.extend(signal_billing_outlier(con))
    out.extend(signal_rapid_escalation(con))
    out.extend(signal_workforce_impossibility(con))
    out.extend(signal_shared_official(con))
    out.extend(signal_geographic_implausibility(con))
    return out
