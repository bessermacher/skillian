---
name: data-investigation
description: Diagnose why data is missing from the Consolidated Management PnL report.
version: "2.0.0"
domain: sap
tags:
  - investigation
  - diagnostics
  - consolidation
connector: datasphere
---

# Data Investigation Skill

Finds out why data is missing from the Consolidated Management PnL report (CM PnL), the main
group consolidation report in SAP BPC.

## Instructions

Data reaches the report in this order:

    Source systems -> BPC mart (CV_ZFI_AA01) -> Reporting (CV_ZBC_AA61, forecast in CV_ZBC_AA62)

Consolidation assigns each company a scope. S_LEGAL, S_LEGAL_DKK and S_LEGAL_SPECIAL are legal
consolidation scopes. S_NONE means that only currency conversion ran and consolidation stopped,
either because the company has no ownership record for the period or because the run failed.

`run_investigation` follows this chain and returns an `outcome`:

- `data_present`: the data is there, so look at the report configuration or user filters
- `data_nets_to_zero`: rows exist, but their amounts cancel out
- `not_in_scope`: consolidation stopped because the company has no ownership record
- `consolidation_incomplete`: the company is in scope, but consolidation did not finish
- `reporting_load_missing`: the data is in the BPC mart but not in reporting
- `upstream_missing`: the data is in neither place
- `non_standard_scope`: the data has scopes that need a manual check
- `inconclusive`: a query failed, so the cause is unknown

Base the answer on `conclusion` and `evidence`. For `inconclusive`, say which query failed and
do not suggest a root cause.

## When to Use

The user reports missing, empty or incomplete data in the report, or asks why a company, period
or version does not show up.

## Examples

<examples>

<example>
User: "CM PnL has no forecast for CoCd 1110 in Dec 24"

`run_investigation(company_code="1110", fiscal_period="2024012", version="021")`
</example>

<example>
User: "Actuals are missing for 1110 and 2200 in January 2025"

`run_investigation(company_code="1110", fiscal_period="2025001")`
`run_investigation(company_code="2200", fiscal_period="2025001")`
</example>

<example>
User: "Data is missing for company 1110"

No fiscal period was given, so ask for it before calling a tool.
</example>

</examples>
