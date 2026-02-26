from __future__ import annotations

import duckdb


def _q(path: str) -> str:
    return path.replace("'", "''")


def create_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(database=":memory:")
    con.execute("PRAGMA threads=4")
    con.execute("PRAGMA enable_progress_bar=false")
    return con


def prepare_tables(con: duckdb.DuckDBPyConnection, medicaid_path: str, leie_path: str, nppes_path: str) -> None:
    medicaid = _q(medicaid_path)
    leie = _q(leie_path)
    nppes = _q(nppes_path)

    con.execute(
        f"""
        CREATE OR REPLACE VIEW medicaid_raw AS
        SELECT
          regexp_replace(CAST(BILLING_PROVIDER_NPI_NUM AS VARCHAR), '[^0-9]', '', 'g') AS BILLING_PROVIDER_NPI_NUM,
          regexp_replace(CAST(SERVICING_PROVIDER_NPI_NUM AS VARCHAR), '[^0-9]', '', 'g') AS SERVICING_PROVIDER_NPI_NUM,
          CAST(HCPCS_CODE AS VARCHAR) AS HCPCS_CODE,
          CAST(CLAIM_FROM_MONTH AS DATE) AS CLAIM_FROM_MONTH,
          COALESCE(TOTAL_UNIQUE_BENEFICIARIES, 0)::DOUBLE AS TOTAL_UNIQUE_BENEFICIARIES,
          COALESCE(TOTAL_CLAIMS, 0)::DOUBLE AS TOTAL_CLAIMS,
          COALESCE(TOTAL_PAID, 0)::DOUBLE AS TOTAL_PAID
        FROM read_parquet('{medicaid}')
        """
    )

    con.execute(
        f"""
        CREATE OR REPLACE VIEW leie_raw AS
        SELECT *
        FROM read_csv_auto('{leie}', HEADER=TRUE, ALL_VARCHAR=TRUE, IGNORE_ERRORS=TRUE)
        """
    )

    con.execute(
        f"""
        CREATE OR REPLACE VIEW nppes_raw AS
        SELECT *
        FROM read_csv_auto('{nppes}', HEADER=TRUE, ALL_VARCHAR=TRUE, IGNORE_ERRORS=TRUE)
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP VIEW leie_norm AS
        SELECT
          regexp_replace(NULLIF(trim(NPI), ''), '[^0-9]', '', 'g') AS npi,
          upper(NULLIF(trim(LASTNAME), '')) AS last_name,
          upper(NULLIF(trim(FIRSTNAME), '')) AS first_name,
          upper(NULLIF(trim(BUSNAME), '')) AS bus_name,
          upper(NULLIF(trim(STATE), '')) AS state,
          NULLIF(trim(EXCLTYPE), '') AS excltype,
          CASE WHEN length(trim(EXCLDATE)) = 8 THEN strptime(trim(EXCLDATE), '%Y%m%d')::DATE END AS excl_date,
          CASE WHEN length(trim(REINDATE)) = 8 THEN strptime(trim(REINDATE), '%Y%m%d')::DATE END AS reindate
        FROM leie_raw
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP VIEW nppes_norm AS
        SELECT
          regexp_replace(NULLIF(trim("NPI"), ''), '[^0-9]', '', 'g') AS npi,
          NULLIF(trim("Entity Type Code"), '') AS entity_type_code,
          NULLIF(trim("Provider Organization Name (Legal Business Name)"), '') AS organization_name,
          NULLIF(trim("Provider Last Name (Legal Name)"), '') AS provider_last_name,
          NULLIF(trim("Provider First Name"), '') AS provider_first_name,
          upper(NULLIF(trim("Provider Business Practice Location Address State Name"), '')) AS state,
          NULLIF(trim("Provider Business Practice Location Address Postal Code"), '') AS postal_code,
          NULLIF(trim("Healthcare Provider Taxonomy Code_1"), '') AS taxonomy_code,
          COALESCE(
            try_strptime(trim("Provider Enumeration Date"), '%m/%d/%Y')::DATE,
            try_strptime(trim("Provider Enumeration Date"), '%Y-%m-%d')::DATE,
            try_strptime(trim("Provider Enumeration Date"), '%Y%m%d')::DATE
          ) AS enumeration_date,
          upper(NULLIF(trim("Authorized Official Last Name"), '')) AS auth_official_last_name,
          upper(NULLIF(trim("Authorized Official First Name"), '')) AS auth_official_first_name
        FROM nppes_raw
        WHERE regexp_replace(NULLIF(trim("NPI"), ''), '[^0-9]', '', 'g') IS NOT NULL
          AND length(regexp_replace(NULLIF(trim("NPI"), ''), '[^0-9]', '', 'g')) = 10
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP VIEW leie_matched AS
        WITH direct_npi AS (
          SELECT
            npi,
            excl_date,
            reindate,
            excltype
          FROM leie_norm
          WHERE npi IS NOT NULL AND length(npi) = 10
        ),
        fallback_name_state AS (
          SELECT
            n.npi,
            l.excl_date,
            l.reindate,
            l.excltype
          FROM leie_norm l
          JOIN nppes_norm n
            ON l.npi IS NULL
           AND l.state IS NOT NULL
           AND n.state = l.state
           AND (
             (
               l.last_name IS NOT NULL AND l.first_name IS NOT NULL
               AND upper(COALESCE(n.provider_last_name, '')) = l.last_name
               AND upper(COALESCE(n.provider_first_name, '')) = l.first_name
             )
             OR
             (
               l.bus_name IS NOT NULL
               AND upper(COALESCE(n.organization_name, '')) = l.bus_name
             )
           )
          WHERE n.npi IS NOT NULL
        ),
        combined AS (
          SELECT * FROM direct_npi
          UNION ALL
          SELECT * FROM fallback_name_state
        )
        SELECT
          npi,
          MIN(excl_date) AS excl_date,
          MAX(reindate) AS reindate,
          ANY_VALUE(excltype) AS excltype
        FROM combined
        GROUP BY 1
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE provider_month_any AS
        WITH expanded AS (
          SELECT
            BILLING_PROVIDER_NPI_NUM AS npi,
            date_trunc('month', CLAIM_FROM_MONTH)::DATE AS claim_month,
            TOTAL_UNIQUE_BENEFICIARIES AS total_unique_beneficiaries,
            TOTAL_CLAIMS AS total_claims,
            TOTAL_PAID AS total_paid
          FROM medicaid_raw
          UNION ALL
          SELECT
            SERVICING_PROVIDER_NPI_NUM AS npi,
            date_trunc('month', CLAIM_FROM_MONTH)::DATE AS claim_month,
            TOTAL_UNIQUE_BENEFICIARIES AS total_unique_beneficiaries,
            TOTAL_CLAIMS AS total_claims,
            TOTAL_PAID AS total_paid
          FROM medicaid_raw
        )
        SELECT
          npi,
          claim_month,
          SUM(total_unique_beneficiaries) AS total_unique_beneficiaries,
          SUM(total_claims) AS total_claims,
          SUM(total_paid) AS total_paid
        FROM expanded
        WHERE npi IS NOT NULL AND length(npi) = 10
        GROUP BY 1, 2
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE provider_month_billing AS
        SELECT
          BILLING_PROVIDER_NPI_NUM AS npi,
          date_trunc('month', CLAIM_FROM_MONTH)::DATE AS claim_month,
          SUM(TOTAL_UNIQUE_BENEFICIARIES) AS total_unique_beneficiaries,
          SUM(TOTAL_CLAIMS) AS total_claims,
          SUM(TOTAL_PAID) AS total_paid
        FROM medicaid_raw
        WHERE BILLING_PROVIDER_NPI_NUM IS NOT NULL
          AND length(BILLING_PROVIDER_NPI_NUM) = 10
        GROUP BY 1, 2
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE provider_all_time AS
        SELECT
          npi,
          SUM(total_paid) AS total_paid_all_time,
          SUM(total_claims) AS total_claims_all_time,
          SUM(total_unique_beneficiaries) AS total_unique_beneficiaries_all_time
        FROM provider_month_billing
        GROUP BY 1
        """
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP VIEW provider_enriched AS
        SELECT
          p.npi,
          p.total_paid_all_time,
          p.total_claims_all_time,
          p.total_unique_beneficiaries_all_time,
          n.entity_type_code,
          n.organization_name,
          n.provider_last_name,
          n.provider_first_name,
          n.state,
          n.postal_code,
          n.taxonomy_code,
          n.enumeration_date,
          n.auth_official_last_name,
          n.auth_official_first_name
        FROM provider_all_time p
        LEFT JOIN nppes_norm n USING (npi)
        """
    )


def total_providers_scanned(con: duckdb.DuckDBPyConnection) -> int:
    row = con.execute("SELECT COUNT(*) FROM provider_all_time").fetchone()
    return int(row[0] if row else 0)
