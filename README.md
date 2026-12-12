# Luma — Windows Voice AI Assistant

Luma is a lightweight, Hindi/Hinglish + English Windows desktop voice assistant with a Live2D avatar, streaming TTS, echo-shielded barge-in, direct PC control, local screen vision, Markdown skills, voice macros, local document RAG, and capped sub-agents.

## Structure
- `run_luma.py` — Streaming LLM + pipelined TTS, echo-aware VAD barge-in, memory, and addon wiring
- `luma_addons/`
  - `tool_router.py` — Unified direct tool registry (no-LLM, no-CMD fast PC commands)
  - `skills_loader.py` — Dynamic Markdown skill loader (`skills/*.md`)
  - `macros.py` — Voice-managed multi-step shortcuts with destructive-action confirmation
  - `doc_rag.py` — Lightweight local TF-IDF RAG for `documents/` (PDF, TXT, MD, DOCX)
  - `subagent.py` — Capped 2-step sub-agent coordinator for large research/file tasks
- `skills/` — Example Markdown skills (`study_mode.md`, `pc_cleanup_report.md`, `daily_summary.md`)
- `assets/` — Live2D avatar (`hiyori`) & bundled fonts

## Setup
1. Copy `.env.example` to `.env` and add your `TOKEN` (Groq) and `ELEVEN_LAB` (ElevenLabs) keys.
2. Place any personal PDF/TXT/MD/DOCX files in `documents/` for local Q&A.
3. Add custom skills as `.md` files in `skills/`.
