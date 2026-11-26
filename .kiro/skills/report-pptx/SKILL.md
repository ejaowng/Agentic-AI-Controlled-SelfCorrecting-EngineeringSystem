---
name: report-pptx-generation
description: Rules for generating PowerPoint test reports from template.pptx. Use when generating report.pptx output for a completed mission.
---

# PPTX Report Generation

## Template Inspection (MANDATORY — before generating)

Before generating report.pptx, you MUST run a full structural inspection of `template.pptx` and record:

- Each slide's shapes: name, type, position (left, top), size (width, height)
- Each placeholder's idx and actual position (read the **slide**, not the layout)
- Each paragraph's font size (in EMU), bold, alignment, and level
- Any TextBox shapes: their exact position, word_wrap, font size

**Do NOT assume** font sizes, positions, or content structure from slide layout names alone.
The actual slide geometry overrides the layout defaults.

## Output Rules

- Output to `report.pptx` in the mission directory
- Use the exact same format as `template.pptx`
- Modify template slides **in-place** (preserves scheme colors, fonts, styles)
- Replicate the exact structure: same shape names, positions, font sizes, paragraph order

## Slide Content Rules

- Results and evidence proving the test passed must be on a **separate dedicated slide** (not on the test description slide)
- Each slide must have a proper title
- Title and content of each slide must not overlap
- Text must not overflow its placeholder

### Overflow Check

Before saving, estimate total text height (lines × font size × 1.4 spacing) and verify it is less than the placeholder height.

## Content Structure

Each test scenario produces slides with this structure:
1. Objective
2. (blank line)
3. Configuration
4. (blank line)
5. Actions
6. (blank line)
7. Pass/Fail Criteria

Then a separate slide for:
- Evidence / Results proving the test passed

## Template Location

The template is at: `knowledge/template.pptx`
