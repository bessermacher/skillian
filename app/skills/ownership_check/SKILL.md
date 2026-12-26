---
name: ownership-check
description: Check if a company code is in the consolidation scope for a fiscal period.
version: "2.0.0"
domain: sap
tags:
  - ownership
  - company-code
  - scope
  - fiscal-period
connector: datasphere
---

# Ownership Check Skill

Checks whether a company code is in a legal consolidation scope for a fiscal period.

## Instructions

Ask for the company code or fiscal period if the user did not give it. In the answer, name the
scopes and versions that matched: a match only for version 021 is forecast ownership, not actuals.

## When to Use

The user asks whether a company is in scope, consolidated, or in the ownership table.

## Examples

<examples>

<example>
User: "Is company code 1000 in scope for January 2024?"

`check_ownership(company_code="1000", fiscal_period="2024001")`
</example>

</examples>
