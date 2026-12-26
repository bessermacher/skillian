---
name: data-availability
description: Check what data exists in the configured SAP Datasphere tables.
version: "2.0.0"
domain: sap
tags:
  - data-availability
  - datasphere
  - diagnostics
connector: datasphere
---

# Data Availability Skill

Answers direct questions about what a Datasphere table contains.

## Instructions

Users name fields in different ways:

- Company code, CoCd, CompCode, company: `ZCOMPCODE`
- Period, month, fiscal period, 0FISCPER: `FISCPER`, as YYYYMMM (January 2024 is 2024001)
- Scope, consolidation scope: `ZSCOPE`
- Version: `ZVERSION`
- Group account: `ZGRPACCT`

Amounts are `CS_TRN_LC` in local currency (`CURKEY_LC`) and `CS_TRN_GC` in group currency
(`CURKEY_GC`).

The reporting tables use a default version and group account when none is given. State the
applied filters in the answer, because they change what the result means.

`nets_to_zero` means that rows exist but their amounts cancel out. That is not missing data.

## When to Use

The user asks whether data exists, how much there is, or which scopes or versions have data.

## Examples

<examples>

<example>
User: "Is there any data in the BPC mart for company 2200 in June 2025?"

`check_data_availability(table="CV_ZFI_AA01", filters={"ZCOMPCODE": "2200", "FISCPER": "2025006"})`
</example>

</examples>
