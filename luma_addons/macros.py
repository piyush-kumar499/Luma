"""Stage 3 — Voice-managed Macros (local shortcuts with destructive confirmation)."""
import json
import os
import re

_DESTRUCTIVE_ACTIONS = {"close_app", "delete", "shutdown", "restart", "send_email", "send_whatsapp"}


class MacroManager:
    def __init__(self, root_dir, registry, log):
        self.path = os.path.join(root_dir, "macros.json")
        self.registry = registry
        self.log = log
        self.macros = self._load()
        self._pending_confirm = None  # {"macro_name": ..., "steps": [...]}

    def _load(self):
        if os.path.isfile(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.macros, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.log.error(f"Macro save error: {e}")

    def _parse_steps_text(self, steps_text):
        steps = []
        for raw in re.split(r"[,+]| aur | and | then ", steps_text, flags=re.IGNORECASE):
            s = raw.strip(" ।.!?")
            if not s:
                continue
            sl = s.lower()
            if "chrome" in sl:
                steps.append({"tool": "close_app" if ("close" in sl or "band" in sl) else "open_app", "args": {"target": "chrome", "label": "Chrome"}})
            elif "notes" in sl or "documents" in sl:
                steps.append({"tool": "open_folder", "args": {"target": "documents", "label": "Documents"}})
            elif "downloads" in sl:
                steps.append({"tool": "open_folder", "args": {"target": "downloads", "label": "Downloads"}})
            elif "timer" in sl:
                m = re.search(r"(\d+)", sl)
                mins = int(m.group(1)) if m else 25
                steps.append({"tool": "set_timer", "args": {"minutes": mins}})
            elif "volume" in sl or "आवाज" in sl:
                m = re.search(r"(\d+)", sl)
                if m:
                    steps.append({"tool": "volume", "args": {"mode": "set", "value": int(m.group(1))}})
                elif "down" in sl or "kam" in sl or "lower" in sl or "कम" in sl:
                    steps.append({"tool": "volume", "args": {"mode": "down"}})
                else:
                    steps.append({"tool": "volume", "args": {"mode": "up"}})
            elif "notepad" in sl:
                steps.append({"tool": "open_app", "args": {"target": "notepad", "label": "Notepad"}})
            elif "screenshot" in sl:
                steps.append({"tool": "screenshot", "args": {}})
        return steps

    def handle_voice(self, query, assistant=None):
        q = re.sub(r"^(?:hey|ok|suno|hello|लूमा|luma)[,\s]+", "", query.strip(), flags=re.IGNORECASE).strip("।.!? ")
        ql = q.lower()

        # Pending destructive macro confirmation
        if self._pending_confirm:
            if re.search(r"\b(yes|haan|ha|ok|kar do|confirm|theek)\b|हाँ|कर दो", ql):
                pend = self._pending_confirm
                self._pending_confirm = None
                return self._execute_steps(pend["name"], pend["steps"], assistant, skip_confirm=True)
            if re.search(r"\b(no|nahi|cancel|stop|mat)\b|नहीं|कैंसिल", ql):
                self._pending_confirm = None
                return "ठीक है, macro cancel कर दिया है।"

        # List macros
        if re.search(r"\b(list|show|kaunse|kya)\b.*\bmacros?\b|\bmacros?\b.*\b(list|dikhao|batao)\b", ql):
            if not self.macros:
                return "अभी कोई macro save नहीं है।"
            names = ", ".join(self.macros.keys())
            return f"ये macros save हैं: {names}."

        # Delete macro
        m_del = re.match(r"^(?:delete|remove|hatao)\s+macro\s+(.+)$", ql) or re.match(r"^macro\s+(.+?)\s+(?:delete|remove|hatao)\s*(?:karo)?$", ql)
        if m_del:
            name = m_del.group(1).strip()
            if name in self.macros:
                del self.macros[name]
                self._save()
                return f"Macro '{name}' delete कर दिया है।"
            return f"Macro '{name}' नहीं मिला।"

        # Create / Edit macro: "create macro study mode: open chrome, ..."
        m_create = re.match(r"^(?:create|add|make|save|edit|update|banao)\s+macro\s+([^:]+?)\s*(?::|to|as|->|ke liye)\s*(.+)$", q, re.IGNORECASE)
        if m_create:
            name = m_create.group(1).strip().lower()
            steps = self._parse_steps_text(m_create.group(2))
            if not steps:
                return "Macro के steps समझ नहीं आए। जैसे बोलो: create macro study mode: open chrome, open notes, 25 minute timer, volume 30."
            self.macros[name] = steps
            self._save()
            return f"Macro '{name}' {len(steps)} steps के साथ save कर दिया है।"

        # Run macro by exact name or "run <name>"
        run_name = None
        m_run = re.match(r"^(?:run|start|execute|chalao)\s+(?:macro\s+)?(.+)$", ql)
        if m_run and m_run.group(1).strip() in self.macros:
            run_name = m_run.group(1).strip()
        elif ql in self.macros:
            run_name = ql

        if run_name:
            return self._execute_steps(run_name, self.macros[run_name], assistant, skip_confirm=False)

        return None

    def _execute_steps(self, name, steps, assistant, skip_confirm=False):
        if not skip_confirm:
            for st in steps:
                if st.get("tool") in _DESTRUCTIVE_ACTIONS:
                    self._pending_confirm = {"name": name, "steps": steps}
                    return f"Macro '{name}' में '{st['tool']}' जैसा action है — पक्का चला दूँ? हाँ या ना बोलो।"
        done = 0
        for st in steps:
            tname = st.get("tool")
            args = st.get("args", {})
            if tname in self.registry.tools:
                self.registry.run(tname, args, assistant)
                done += 1
        return f"Macro '{name}' पूरा हो गया ({done} steps चला दिए)।"
