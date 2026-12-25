# ADR-0011 — Diagrams in the source PRD as figure transcripts

**Date:** 2026-09-30 · **Status:** accepted · **PRD:** 2.6.0 (F-46, R-16) ·
**Amended:** 2026-12-25 (milestones: text diagrams at M7, ADR-0028; draw.io / SVG and images Later since
PRD 2.21.0)

## Context

Real source PRDs carry UML diagrams: activity flows, state machines, sequence and class diagrams.
F-01 converts a docx to Markdown, so pictures are silently dropped, and with them some of the most
checkable requirements (allowed transitions, call order, retry loops). Diagrams arrive in three
forms with very different reliability: text (Mermaid / PlantUML code), embedded vector drawings
(draw.io, SVG, with XML inside the docx) and raster images (PNG screenshots).

Two existing rules constrain the design: the snapshot is a deterministic conversion that humans
never edit (AP-12), and every requirement quotes its source verbatim (F-09). A picture has no
verbatim text to quote.

## Decision

1. **Unify every diagram into one form**, a `FigureTranscript`: figure id, anchor, caption, Mermaid
   text and a flat list of facts (nodes, labelled edges, notes attached to nodes). Downstream steps
   (extraction, retrieval, checks) never see the original form.
2. **Transcripts live alongside the snapshot, not inside it**, like review comments. The snapshot
   stays deterministic; a transcript is keyed by the hash of its image or text block and reused
   while that hash is unchanged, so an unchanged picture costs zero tokens (G-6).
3. **Most reliable method first:** text diagrams are parsed by code (M3); draw.io / SVG are read
   from their XML (M6); only raster images go to a vision model (M6), through `LLMClient` and the
   accounting wrapper, with a versioned prompt in `prompts/transcribe_figure/`.
4. **Grounding:** a requirement from a figure quotes a transcript fact and carries the figure
   anchor; the gate verifies the quote against the transcript. Vision transcripts are flagged
   `ai_transcribed` and approved together with the requirement set (F-04).
5. **Chunking:** a figure is one unsplittable chunk with its heading and caption; a large figure is
   split by subgraph or swimlane, each chunk keeping the figure id.
6. Code: `adapters/documents/diagrams.py`, model `FigureTranscript` in `domain/models.py`, table
   `figure_transcripts` (INSERT only).

## Consequences

- State and activity diagrams give the strongest drift signals: a transition in code that the
  diagram lacks → `UNDOCUMENTED_BEHAVIOUR`; a drawn transition absent in code → `MISSING`.
- New risk R-16 (vision invents or drops arrows); mitigated by preferring deterministic parsing,
  human approval and eval cases with planted diagrams.
- M3 grows only by a small deterministic parser; the vision work uses the week-19 buffer.
