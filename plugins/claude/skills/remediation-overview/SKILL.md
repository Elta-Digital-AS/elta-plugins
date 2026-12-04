---
name: remediation-overview
description: Identify Elta observations still recorded as open or in progress, or explain recorded remediation requirements and evidence gaps.
---

Read [the read contract](../_shared/read-contract.md) before using any tool; use its installed-profile discovery and bounded metadata-read path.

1. Confirm one property. Define outstanding as recorded `open` or `in_progress`, unless the user specifies another recorded-state question.
2. Read the two status-filtered observation lists with bounded paging, sharing the page/detail budget across both lists. Track each list's completion separately and deduplicate by observation ID.
3. Read relevant details for requirements or latest remediation evidence. A picture/comment requirement is distinct from supplied evidence. Describe only evidence the permitted reads return.
4. Present outstanding findings with references, recorded grades/status and documented next work. State unresolved evidence gaps and incomplete scans. «No matching authorized findings» is appropriate only after both scans finish; it is not a safety certificate.
