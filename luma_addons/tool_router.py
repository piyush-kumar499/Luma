"""Stage 1 — Clean unified tool registry & instant no-LLM command router."""
import os
import re
import time
import urllib.parse
import webbrowser
from datetime import datetime


class UnifiedToolRegistry:
    """Single registry for direct fast commands + LLM tool execution logging."""

    def __init__(self, log):
        self.log = log
        self.tools = {}
        self._register_defaults()

    def register(self, name, description, inputs, fn, destructive=False):
        self.tools[name] = {
            "name": name,
            "description": description,
            "inputs": inputs,
            "fn": fn,
            "destructive": destructive,
        }

    def run(self, name, args=None, assistant=None):
        t0 = time.monotonic()
        entry = self.tools.get(name)
        if not entry:
            return None
        res = entry["fn"](args or {}, assistant)
        ms = int((time.monotonic() - t0) * 1000)
        self.log.info(f"Tool Ran | tool={name} | ms={ms}")
        return res

    def _register_defaults(self):
        self.register("get_time", "Get current local time", {}, lambda a, _: f"अभी {datetime.now().strftime('%I:%M %p').lstrip('0')} हो रहे हैं।")
        self.register("get_date", "Get today's date", {}, lambda a, _: f"आज {datetime.now().strftime('%d %B %Y')} है।")

        def _open_app(a, _):
            import aisha.system.actions as act
            target = a.get("target", "")
            if target == "youtube":
                webbrowser.open("https://www.youtube.com")
            else:
                act.execute_action({"action": "open_app", "target": target})
            return f"ठीक है, {a.get('label', target)} खोल दिया है।"

        def _close_app(a, _):
            import aisha.system.actions as act
            target = a.get("target", "")
            act.execute_action({"action": "close_app", "target": target})
            return f"ठीक है, {a.get('label', target)} बंद कर दिया है।"

        def _open_folder(a, _):
            import aisha.system.actions as act
            target = a.get("target", "")
            act.execute_action({"action": "open_folder", "target": target})
            return f"ठीक है, {a.get('label', target)} फ़ोल्डर खोल दिया है।"

        def _volume(a, _):
            import aisha.system.actions as act
            mode = a.get("mode", "up")
            val = str(a.get("value", ""))
            if mode == "mute":
                act.execute_action({"action": "mute", "target": ""})
                return "आवाज़ म्यूट/अनम्यूट कर दी है।"
            if mode == "set":
                act.execute_action({"action": "set_volume", "target": val})
                return f"आवाज़ {val} percent पर सेट कर दी है।"
            if mode == "down":
                act.execute_action({"action": "volume_down", "target": ""})
                return "आवाज़ कम कर दी है।"
            act.execute_action({"action": "volume_up", "target": ""})
            return "आवाज़ बढ़ा दी है।"

        def _screenshot(a, ast):
            if ast and hasattr(ast, "agent"):
                ast.agent.tools.execute("inspect_screen", {"save_screenshot": True})
            return "स्क्रीनशॉट ले लिया है।"

        def _yt_play(a, _):
            q = a.get("query", "")
            webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote(q))
            return f"ठीक है, {q} YouTube पर खोल दिया है।"

        def _web_search(a, _):
            q = a.get("query", "")
            webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote(q))
            return f"ठीक है, {q} search कर रही हूँ।"

        def _set_timer(a, ast):
            mins = int(a.get("minutes", 5))
            if ast and hasattr(ast, "agent"):
                ast.agent.tools.execute("timer", {"seconds": mins * 60, "label": a.get("label", "Timer")})
            return f"ठीक है, {mins} मिनट का timer लगा दिया है।"

        self.register("open_app", "Open a Windows application", {"target": "str"}, _open_app)
        self.register("close_app", "Close a running application", {"target": "str"}, _close_app, destructive=True)
        self.register("open_folder", "Open a standard folder", {"target": "str"}, _open_folder)
        self.register("volume", "Adjust or mute volume", {"mode": "str", "value": "int"}, _volume)
        self.register("screenshot", "Take a screenshot", {}, _screenshot)
        self.register("youtube_play", "Search/play song on YouTube", {"query": "str"}, _yt_play)
        self.register("web_search", "Search Google", {"query": "str"}, _web_search)
        self.register("set_timer", "Start a countdown timer", {"minutes": "int"}, _set_timer)


KNOWN_APPS = {
    "chrome": "chrome", "google chrome": "chrome", "क्रोम": "chrome",
    "notepad": "notepad", "नोटपैड": "notepad",
    "calculator": "calc", "calc": "calc", "कैलकुलेटर": "calc",
    "youtube": "youtube", "यूट्यूब": "youtube",
    "spotify": "spotify", "स्पॉटिफाई": "spotify",
    "vs code": "code", "vscode": "code", "code": "code",
    "paint": "mspaint", "settings": "ms-settings:", "सेटिंग्स": "ms-settings:",
    "explorer": "explorer", "file explorer": "explorer", "whatsapp": "whatsapp",
}
KNOWN_FOLDERS = {
    "downloads": "downloads", "download": "downloads", "डाउनलोड": "downloads",
    "documents": "documents", "document": "documents", "डॉक्यूमेंट्स": "documents",
    "desktop": "desktop", "डेस्कटॉप": "desktop",
    "pictures": "pictures", "music": "music", "videos": "videos",
}


def route_direct_command(registry, query, assistant=None):
    """Match simple known commands and run directly without LLM."""
    q = re.sub(r"^(?:hey|ok|suno|hello|लूमा|luma)[,\s]+", "", query.strip(), flags=re.IGNORECASE).strip("।.!? ")
    ql = q.lower()

    if re.search(r"\b(time|kitne baje|kya baj|samay)\b|समय|बजे|टाइम", ql):
        return registry.run("get_time", {}, assistant)
    if re.search(r"\b(date|aaj ki tarikh|kaun sa din)\b|तारीख|तारीख़", ql):
        return registry.run("get_date", {}, assistant)

    if re.search(r"\bmute\b|म्यूट|unmute|अनम्यूट", ql):
        return registry.run("volume", {"mode": "mute"}, assistant)
    m_vol = re.search(r"(?:volume|आवाज़|आवाज).*?(\d{1,3})", ql)
    if m_vol:
        lvl = max(0, min(100, int(m_vol.group(1))))
        return registry.run("volume", {"mode": "set", "value": lvl}, assistant)
    if re.search(r"(?:volume|आवाज़|आवाज).*(?:up|badhao|tej|ज्यादा|बढ़ा)|(?:badhao|tej).*volume", ql):
        return registry.run("volume", {"mode": "up"}, assistant)
    if re.search(r"(?:volume|आवाज़|आवाज).*(?:down|kam|dhire|कम|घटा)|(?:kam).*volume", ql):
        return registry.run("volume", {"mode": "down"}, assistant)

    if re.search(r"\bscreenshot\b|स्क्रीनशॉट", ql):
        return registry.run("screenshot", {}, assistant)

    m_timer = re.search(r"(\d{1,3})\s*(?:min|minute|minutes|मिनट)\s*(?:ka\s+)?timer", ql)
    if m_timer:
        return registry.run("set_timer", {"minutes": int(m_timer.group(1))}, assistant)

    m_open = re.match(r"^(?:open|launch|start|खोलो|खोल|चलाओ)\s+(.+)$", ql) or re.match(r"^(.+?)\s+(?:open|kholo|khol|khol do|open karo|chalu karo|खोलो|खोल दो|चलाओ)$", ql)
    if m_open:
        target = m_open.group(1).strip("।.!? ")
        if target in KNOWN_FOLDERS:
            return registry.run("open_folder", {"target": KNOWN_FOLDERS[target], "label": target}, assistant)
        if target in KNOWN_APPS:
            return registry.run("open_app", {"target": KNOWN_APPS[target], "label": target}, assistant)

    m_close = re.match(r"^(?:close|बंद करो|बंद कर)\s+(.+)$", ql) or re.match(r"^(.+?)\s+(?:close|band karo|band kar|close karo|बंद करो|बंद कर दो)$", ql)
    if m_close:
        target = m_close.group(1).strip("।.!? ")
        if target in KNOWN_APPS:
            return registry.run("close_app", {"target": KNOWN_APPS[target], "label": target}, assistant)

    m_yt = re.match(r"^(?:youtube\s+(?:par|pe)\s+)?(.+?)\s+(?:gaana|gana|song|video)?\s*(?:bajao|baja do|chalao|chala do|play karo|play kar)\s*(?:youtube\s+(?:par|pe))?$", ql)
    if m_yt and len(m_yt.group(1).strip()) > 1:
        song = re.sub(r"\b(koi|ek|naya|new|wala|ka|ki|ke|gaana|gana|song|youtube|par|pe)\b", " ", m_yt.group(1)).strip()
        song = re.sub(r"\s+", " ", song) or m_yt.group(1).strip()
        return registry.run("youtube_play", {"query": song}, assistant)

    m_search = re.match(r"^(?:google par|google pe|web par)?\s*(.+?)\s+(?:search karo|search kar|dhundho|खोजो)$", ql)
    if m_search and len(m_search.group(1)) > 1:
        return registry.run("web_search", {"query": m_search.group(1).strip()}, assistant)

    return None
