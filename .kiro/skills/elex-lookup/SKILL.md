---
name: elex-lookup
description: Search Ericsson CPI documentation via elex-cli. Use when verifying expected feature behavior, checking configuration parameters, or referencing official specifications during analysis.
---

# Ericsson CPI Documentation Lookup (elex-cli)

## Quick Reference

```bash
# Ask a question (primary — subagent searches and answers autonomously)
elex-cli ask "how does feature X handle condition Y"

# Browse active libraries
elex-cli list-active

# Get library details (discover document filenames)
elex-cli library-metadata "EN/LZN 799 2001 R27Y"

# Read a specific document
elex-cli doc-content "filename.html"

# Read large documents (chunked)
elex-cli doc-chunked "filename.html" --chunk 1
```

## When to Use

| Situation | Action |
|-----------|--------|
| Verifying expected behavior before classifying FEATURE_DEFECT | `elex-cli ask` |
| Checking if test plan assumptions align with documented behavior | `elex-cli ask` |
| Looking up correct MO parameter values, ranges, defaults | `elex-cli ask` |
| Tracing failure paths — verify expected system behavior at each layer | `elex-cli ask` |
| Regression determination — check if behavior changed between releases | Browse + read |
| Ambiguous failure — unsure if test or product is wrong | `elex-cli ask` |

## Strategy Options

```bash
elex-cli ask "question" --strategy auto|browse|vector
```

- `auto` (default): Classifies question, picks best method, retries if low confidence
- `browse`: Direct file browsing — better for conceptual questions ("how does X work")
- `vector`: Semantic vector search — better for specific lookups ("default value of Y")

## Typical Workflow

1. **Quick answer**: `elex-cli ask "your question"` — use this first
2. **Deep dive**: `elex-cli list-active` → find library → `library-metadata` → `doc-content`

## Citing Sources

When documentation informs a classification or analysis, cite:
- Library identity (e.g., `EN/LZN 799 2001 R27Y`)
- Document filename

## ELEX Web Links

```
https://cpistore.internal.ericsson.com/elex?LI=<library_identity>&FN=<filename>
```
