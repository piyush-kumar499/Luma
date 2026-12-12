"""Stage 2 — Dynamic Markdown skills loader (lightweight index on startup, full text on match)."""
import os
import re


class SkillsManager:
    def __init__(self, root_dir):
        self.skills_dir = os.path.join(root_dir, "skills")
        os.makedirs(self.skills_dir, exist_ok=True)
        self.index = []  # [{"name", "desc", "triggers", "path"}]
        self.reload()

    def reload(self):
        self.index = []
        if not os.path.isdir(self.skills_dir):
            return
        for fname in sorted(os.listdir(self.skills_dir)):
            if not fname.lower().endswith(".md"):
                continue
            fpath = os.path.join(self.skills_dir, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    lines = [ln.strip() for ln in f.readlines()[:15]]
                name = fname[:-3].replace("_", " ").replace("-", " ")
                desc = ""
                triggers = [name.lower()]
                for ln in lines:
                    if ln.startswith("# "):
                        name = ln[2:].strip()
                    elif ln.lower().startswith("description:"):
                        desc = ln.split(":", 1)[1].strip()
                    elif ln.lower().startswith("triggers:"):
                        t_raw = ln.split(":", 1)[1]
                        triggers.extend([t.strip().lower() for t in t_raw.split(",") if t.strip()])
                if not desc:
                    desc = f"Skill for {name}"
                triggers.append(name.lower())
                self.index.append({
                    "name": name,
                    "desc": desc[:100],
                    "triggers": list(dict.fromkeys(triggers)),
                    "path": fpath,
                })
            except Exception:
                pass

    def get_summary_line(self):
        if not self.index:
            return ""
        items = [f"{s['name']}: {s['desc']}" for s in self.index[:10]]
        return "Available skills: " + " | ".join(items)

    def match_and_load(self, query):
        ql = str(query or "").lower()
        for s in self.index:
            if any(t in ql for t in s["triggers"] if len(t) >= 3):
                try:
                    with open(s["path"], "r", encoding="utf-8") as f:
                        content = f.read().strip()
                    return s["name"], content[:1400]
                except Exception:
                    return None, ""
        return None, ""
