"""Stage 5 — Lightweight Sub-agent coordinator for big multi-step tasks only."""
import os
import re
import time


_BIG_TASK_RE = re.compile(
    r"(?:research\b.*\band\s+(?:save|write|create|summarize|make)|"
    r"step\s+by\s+step|multi[- ]?step|"
    r"(?:topic|report|summary)\b.*\b(?:save|file|document|likho|banao)|"
    r"रिसर्च.*(?:सेव|फ़ाइल|फाइल|बनाओ|समरी))",
    re.IGNORECASE,
)


def is_big_task(query):
    ql = str(query or "").strip()
    if len(ql) < 22:
        return False
    return bool(_BIG_TASK_RE.search(ql))


def run_big_task(assistant, query, system_prompt, speak_fn, log):
    """Split a big task into 2-3 capped sub-tasks, report progress, and guard against loops."""
    log.info(f"SubAgent starting big task: {query[:100]}")
    speak_fn("ठीक है, बड़ा काम है — इसे steps में पूरा कर रही हूँ।")

    # Sub-task 1: Gather / Research info (capped to 2 steps)
    t0 = time.monotonic()
    research_prompt = (
        f"Step 1 of 2 (Research): For the user request '{query}', gather the key facts using web_research or search_web if needed. "
        "Return concise bullet points (max 150 words). Do not save files yet."
    )
    notes = assistant.agent.run_task(research_prompt, system_prompt=system_prompt, max_steps=2)
    if not notes or "limit लगी" in notes or "connection" in notes.lower():
        return notes or "काम अभी पूरा नहीं हो पाया, थोड़ा रुककर फिर बोलो।"

    speak_fn("आधा हो गया, अब फ़ाइल तैयार कर रही हूँ।")

    # Sub-task 2: Save output file / finalize (capped to 2 steps)
    save_prompt = (
        f"Step 2 of 2 (Finalize): User asked: '{query}'.\n"
        f"Gathered notes:\n{notes[:900]}\n\n"
        "Now save the summary/document using write_file or create_document if requested, "
        "and confirm in 1-2 natural Hindi sentences with the filename."
    )
    final_reply = assistant.agent.run_task(save_prompt, system_prompt=system_prompt, max_steps=2)
    ms = int((time.monotonic() - t0) * 1000)
    log.info(f"SubAgent finished big task in {ms}ms")
    return final_reply
