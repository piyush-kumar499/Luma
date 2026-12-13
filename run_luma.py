import io
import os
import re
import sys
import json
import time
import queue
import ctypes
import tempfile
import threading
import subprocess

# 1. Single-instance guard on Windows + hide all CMD/console windows
if os.name == "nt":
    try:
        _k32 = ctypes.windll.kernel32
        _mutex = _k32.CreateMutexW(None, False, "LumaDesktopAssistantMutex")
        if _k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            sys.exit(0)
    except Exception:
        pass

    _CREATE_NO_WINDOW = 0x08000000
    _CREATE_NEW_CONSOLE = 0x00000010
    _orig_popen = subprocess.Popen

    class _SilentPopen(_orig_popen):
        def __init__(self, *args, **kwargs):
            flags = kwargs.get("creationflags", 0)
            if not (flags & _CREATE_NEW_CONSOLE):
                kwargs["creationflags"] = flags | _CREATE_NO_WINDOW
            super().__init__(*args, **kwargs)

    subprocess.Popen = _SilentPopen

    def _silent_os_system(cmd):
        try:
            r = subprocess.run(
                cmd, shell=True, creationflags=_CREATE_NEW_CONSOLE if False else _CREATE_NO_WINDOW,
                capture_output=True, text=True, timeout=15,
            )
            return r.returncode
        except Exception:
            return 1

    os.system = _silent_os_system

_ROOT_DIR = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

# 2. Load .env early (read-only, never modifies .env)
try:
    import aisha.config as _cfg
    _cfg.load_config()
except Exception:
    pass

import aisha.utils.logger as _logger_mod
_log = _logger_mod.log

# 3. Compact prompts/tools, dynamic 0-tool chat vs task filtering, real error logging & 429 handling
try:
    import aisha.core.agent as _ag
    import aisha.tools.registry as _reg

    _ag.RUNTIME_INSTRUCTIONS = (
        "<runtime_rules>\n"
        "You are Luma, a 22-year-old girl on the user's Windows PC — warm, lively close friend.\n"
        "- Feminine Hindi verbs only (करती हूँ, बताती हूँ, करूँगी); NEVER masculine.\n"
        "- Hindi in Devanagari; app/tech names in Latin. No emojis, brackets, or markdown.\n"
        "- Keep replies concise (1-3 sentences).\n"
        "- For PC/screen tasks: call the matching tool FIRST, then confirm naturally.\n"
        "</runtime_rules>"
    )

    for _td in _reg.TOOL_DEFINITIONS:
        _d = _td.get("description", "")
        if len(_d) > 55:
            _td["description"] = _d[:55].rsplit(" ", 1)[0]
        _props = _td.get("input_schema", {}).get("properties", {})
        for _p in _props.values():
            if isinstance(_p, dict):
                _pd = _p.get("description", "")
                if len(_pd) > 28:
                    _p["description"] = _pd[:28].rsplit(" ", 1)[0]

    if "groq.com" in (os.getenv("BASE_URL") or "").lower() and not os.getenv("AISHA_MAX_TOKENS"):
        os.environ["AISHA_MAX_TOKENS"] = "500"

    _ACTION_HINTS = {
        "open", "close", "launch", "start", "kill", "minimize", "maximize", "focus",
        "screen", "window", "app", "file", "folder", "desktop", "download", "document",
        "read", "write", "copy", "move", "delete", "search", "find", "chrome", "youtube",
        "spotify", "whatsapp", "email", "mail", "volume", "sound", "bright", "mute",
        "lock", "sleep", "restart", "shutdown", "battery", "cpu", "ram", "process",
        "clipboard", "hotkey", "shortcut", "timer", "alarm", "remind", "schedule",
        "task", "note", "photo", "camera", "weather", "music", "song", "lyrics",
        "ppt", "presentation", "excel", "spreadsheet", "url", "link", "news", "skill",
        "खोल", "बंद", "फाइल", "फ़ाइल", "फोल्डर", "स्क्रीन", "आवाज", "आवाज़", "गाना",
        "बजा", "चला", "दिखा", "देख", "ढूंढ", "सर्च", "मौसम", "अलार्म", "याद", "भेज",
        "मिनिमाइज", "बनाओ", "बनाना", "लिखो", "पढ़", "चेक",
    }
    _CORE_TOOLS = {
        "windows_action", "computer_control", "search_web",
    }
    _TOOL_GROUPS = [
        ({"file", "folder", "dir", "desktop", "download", "document", "read", "write", "copy", "move", "delete", "find", "search", "code", "open", "फाइल", "फोल्डर", "खोल", "पढ़", "लिख"},
         {"list_directory", "search_files", "read_file", "write_file", "copy_path", "move_path", "delete_path", "search_and_open_file"}),
        ({"cmd", "shell", "terminal", "powershell", "python", "script", "run", "system", "cpu", "ram", "battery", "volume", "sound", "bright", "mute", "lock", "sleep", "restart", "shutdown", "process", "kill", "clipboard", "paste", "hotkey", "shortcut", "screen", "window", "dekho", "kya hai", "बंद", "आवाज", "आवाज़", "स्क्रीन", "देख"},
         {"inspect_screen", "run_shell", "run_python", "get_system_info", "system_control", "brightness_volume", "process_manager", "clipboard", "hotkey", "get_battery_info"}),
        ({"news", "weather", "web", "url", "link", "research", "music", "song", "lyrics", "youtube", "chrome", "browser", "मौसम", "गाना", "बजा", "न्यूज"},
         {"fetch_url", "web_research", "weather", "music_search", "song_lyrics_generate"}),
        ({"doc", "word", "ppt", "presentation", "slide", "excel", "sheet", "spreadsheet", "बनाओ", "बनाना", "लिखो"},
         {"create_document", "create_presentation", "create_spreadsheet"}),
        ({"whatsapp", "email", "mail", "message", "send", "contact", "call", "भेज"},
         {"send_whatsapp", "send_email", "contacts"}),
        ({"time", "date", "timer", "alarm", "remind", "schedule", "task", "todo", "note", "memory", "remember", "photo", "camera", "selfie", "टाइम", "अलार्म", "याद"},
         {"get_datetime", "timer", "set_alarm", "reminders", "schedule_task", "task_manager", "notes", "memory", "take_photo"}),
    ]

    def _select_tools_for_messages(all_oai_tools, msgs):
        used_names = set()
        last_user = ""
        for m in reversed(msgs or []):
            if m.get("role") == "user" and isinstance(m.get("content"), str):
                last_user = m["content"].lower()
                break
        for m in (msgs or [])[-2:]:
            c = m.get("content", "")
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get("name"):
                        used_names.add(b["name"])
        # Problem 3: Normal chat with no PC/task keywords -> send NO tool schemas
        if not used_names and not any(k in last_user for k in _ACTION_HINTS):
            return []
        used_names.update(_CORE_TOOLS)
        for kws, tools in _TOOL_GROUPS:
            if any(k in last_user for k in kws):
                used_names.update(tools)
        filtered = [t for t in all_oai_tools if t.get("function", {}).get("name") in used_names]
        return filtered or all_oai_tools[:3]

    class _DynamicToolProxy:
        def __init__(self, real_tools):
            self._real = real_tools
            self._current_msgs = []
        @property
        def definitions(self):
            return self._real.definitions
        @property
        def openai_definitions(self):
            return _select_tools_for_messages(self._real.openai_definitions, self._current_msgs)
        def __getattr__(self, name):
            return getattr(self._real, name)

    _orig_agent_init = _ag.AutonomousAgent.__init__
    def _patched_agent_init(self, *args, **kwargs):
        _orig_agent_init(self, *args, **kwargs)
        if not (os.getenv("NVIDIA_API_KEY") or os.getenv("TOKEN_NVIDIA")):
            self.endpoints = [ep for ep in self.endpoints if ep.provider != "NVIDIA NIM"]
        self.tools = _DynamicToolProxy(self.tools)
        self._last_error_kind = None
    _ag.AutonomousAgent.__init__ = _patched_agent_init

    _orig_call_oai = _ag.AutonomousAgent._call_openai_api
    def _streaming_call_oai(self, client, model, system_prompt, messages):
        if isinstance(self.tools, _DynamicToolProxy):
            self.tools._current_msgs = messages
        cb = getattr(self, "_stream_chunk_cb", None)
        interrupt_ev = getattr(self, "_stream_interrupt_ev", None)
        if not cb:
            return _orig_call_oai(self, client, model, system_prompt, messages)

        # Build OpenAI messages & tools identically to _orig_call_oai
        oai_messages = [{"role": "system", "content": system_prompt}]
        for m in messages:
            role = m.get("role", "user")
            content = m.get("content", "")
            if isinstance(content, list):
                if role == "user":
                    tool_results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
                    if tool_results:
                        for tr in tool_results:
                            oai_messages.append({
                                "role": "tool",
                                "tool_call_id": tr.get("tool_use_id", "call_1"),
                                "content": str(tr.get("content", "")),
                            })
                        continue
                elif role == "assistant":
                    tcs = []
                    txt_parts = []
                    for b in content:
                        if isinstance(b, dict):
                            if b.get("type") == "text" and b.get("text"):
                                txt_parts.append(b["text"])
                            elif b.get("type") == "tool_use":
                                tcs.append({
                                    "id": b.get("id", "call_1"),
                                    "type": "function",
                                    "function": {
                                        "name": b.get("name", ""),
                                        "arguments": json.dumps(b.get("input", {})),
                                    },
                                })
                    msg_d = {"role": "assistant", "content": "\n".join(txt_parts) if txt_parts else None}
                    if tcs:
                        msg_d["tool_calls"] = tcs
                    oai_messages.append(msg_d)
                    continue
            oai_messages.append({"role": role, "content": str(content) if not isinstance(content, str) else content})

        tools_param = self.tools.openai_definitions if hasattr(self.tools, "openai_definitions") else None
        self._last_tools_sent = len(tools_param) if tools_param else 0
        self._last_approx_tokens = (
            len(str(system_prompt or ""))
            + sum(len(str(m)) for m in oai_messages)
            + (sum(len(str(t)) for t in tools_param) if tools_param else 0)
        ) // 4
        extra_kwargs = {}
        model_l = (model or "").lower()
        base_l = str(getattr(client, "base_url", "")).lower()
        if any(k in model_l for k in ("gpt-oss", "qwen")) and "groq" in base_l:
            extra_kwargs["extra_body"] = {"reasoning_effort": "low"}

        kwargs = {
            "model": model,
            "messages": oai_messages,
            "max_tokens": self.max_tokens,
            "temperature": 0.68,
            "top_p": 0.9,
            "stream": True,
        }
        if tools_param:
            kwargs["tools"] = tools_param
        kwargs.update(extra_kwargs)

        t_req = time.monotonic()
        self._stream_ttft_ms = None
        stream = client.chat.completions.create(**kwargs)

        raw_parts = []
        tc_acc = {}  # index -> {id, name, args_parts}
        speak_buf = ""
        in_think = False
        has_tool_call = False
        already_emitted = getattr(self, "_stream_spoken_chars", 0)
        emitted_total = 0

        def _flush_speakable(force=False):
            nonlocal speak_buf, emitted_total
            s = speak_buf
            if not s.strip():
                return
            # Strip think/tool_call/markdown/json noise
            s_clean = re.sub(r"<think>.*?</think>|<tool_call>.*?</tool_call>|```.*?```", "", s, flags=re.DOTALL)
            if "{" in s_clean and "}" not in s_clean:
                return
            if re.search(r"^\s*[\{\[]", s_clean):
                return
            words = s_clean.strip().split()
            is_first = (emitted_total == 0)
            should_emit = force or (
                (len(words) >= (3 if is_first else 4) and re.search(r"[।.!?,;—]\s*$", s_clean))
                or len(words) >= (6 if is_first else 11)
            )
            if should_emit and s_clean.strip():
                chunk_txt = s_clean.strip()
                speak_buf = ""
                # Skip already-spoken prefix if retrying after mid-stream failure
                if emitted_total + len(chunk_txt) <= already_emitted:
                    emitted_total += len(chunk_txt)
                    return
                if emitted_total < already_emitted:
                    skip = already_emitted - emitted_total
                    emitted_total += len(chunk_txt)
                    chunk_txt = chunk_txt[skip:].strip()
                    if not chunk_txt:
                        return
                else:
                    emitted_total += len(chunk_txt)
                self._stream_spoken_chars = emitted_total
                cb(chunk_txt)

        for ev in stream:
            if interrupt_ev and interrupt_ev.is_set():
                try:
                    stream.close()
                except Exception:
                    pass
                break
            choices = getattr(ev, "choices", None)
            if not choices:
                continue
            delta = choices[0].delta
            if getattr(delta, "tool_calls", None):
                has_tool_call = True
                for tc in delta.tool_calls:
                    idx = getattr(tc, "index", 0)
                    entry = tc_acc.setdefault(idx, {"id": "", "name": "", "args": []})
                    if getattr(tc, "id", None):
                        entry["id"] = tc.id
                    fn = getattr(tc, "function", None)
                    if fn:
                        if getattr(fn, "name", None):
                            entry["name"] += fn.name
                        if getattr(fn, "arguments", None):
                            entry["args"].append(fn.arguments)
                continue
            tok = getattr(delta, "content", None)
            if tok:
                if self._stream_ttft_ms is None:
                    self._stream_ttft_ms = int((time.monotonic() - t_req) * 1000)
                raw_parts.append(tok)
                if has_tool_call:
                    continue
                if "<think>" in tok:
                    in_think = True
                if in_think:
                    if "</think>" in tok:
                        in_think = False
                        tok = tok.split("</think>", 1)[1]
                    else:
                        continue
                speak_buf += tok
                if re.search(r"[।.!?,;—\n]\s*$", speak_buf) or len(speak_buf.split()) >= (6 if emitted_total == 0 else 11):
                    _flush_speakable(force=False)

        if not has_tool_call and not (interrupt_ev and interrupt_ev.is_set()):
            _flush_speakable(force=True)

        full_text = "".join(raw_parts)
        full_text = re.sub(r"<think>.*?</think>", "", full_text, flags=re.DOTALL).strip()
        blocks = []
        if full_text and not tc_acc:
            blocks.append(_ag._UnifiedBlock(type="text", text=full_text))
        for idx in sorted(tc_acc.keys()):
            entry = tc_acc[idx]
            raw_args = "".join(entry["args"])
            try:
                parsed_args = json.loads(raw_args) if raw_args.strip() else {}
            except Exception:
                parsed_args = {}
            blocks.append(_ag._UnifiedBlock(
                type="tool_use",
                id=entry["id"] or f"call_{idx+1}",
                name=entry["name"],
                input=parsed_args,
            ))
        if not blocks:
            blocks.append(_ag._UnifiedBlock(type="text", text=""))
        return _ag._UnifiedResponse(content=blocks)

    _ag.AutonomousAgent._call_openai_api = _streaming_call_oai

    _KEY_SCRUB_RE = re.compile(r"(gsk_[A-Za-z0-9]{6,}|sk_[A-Za-z0-9]{6,}|sk-[A-Za-z0-9]{6,}|Bearer\s+[A-Za-z0-9._-]{6,})", re.IGNORECASE)
    _RETRY_IN_RE = re.compile(r"try again in\s+([0-9]+(?:\.[0-9]+)?)s", re.IGNORECASE)

    def _parse_err_info(exc):
        status = getattr(exc, "status_code", None)
        msg = _KEY_SCRUB_RE.sub("[REDACTED]", str(exc))
        retry_after = None
        resp = getattr(exc, "response", None)
        if resp is not None and hasattr(resp, "headers"):
            ra = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
            if ra:
                try:
                    retry_after = float(ra)
                except Exception:
                    pass
        if retry_after is None:
            m = _RETRY_IN_RE.search(msg)
            if m:
                try:
                    retry_after = float(m.group(1))
                except Exception:
                    pass
        low = msg.lower()
        if status == 429 or "rate_limit" in low or "rate limit" in low:
            kind = "rate_limit"
        elif status in (401, 403) or "invalid_api_key" in low or "unauthorized" in low:
            kind = "invalid_key"
        elif isinstance(exc, TimeoutError) or "timeout" in low or "timed out" in low:
            kind = "timeout"
        elif isinstance(exc, ConnectionError) or "connection" in low or "dns" in low or "network" in low:
            kind = "network"
        else:
            kind = "api_error"
        return status, retry_after, kind, msg[:260]

    # Problem 5: On 429, switch IMMEDIATELY to next healthy model; only wait if ALL are limited
    def _smart_create_message(self, system_prompt, messages):
        now_m = time.monotonic()
        ordered = self.get_ordered_endpoints()
        active_eps = [e for e in ordered if getattr(e, "_cooldown_until", 0.0) <= now_m]
        cool_eps = [e for e in ordered if getattr(e, "_cooldown_until", 0.0) > now_m]
        endpoints = active_eps if active_eps else cool_eps
        last_exc = None
        last_kind = "network"
        min_retry = None

        for ep in endpoints:
            try:
                if ep.is_openai:
                    res = self._call_openai_api(ep.client, ep.model_name, system_prompt, messages)
                else:
                    res = ep.client.messages.create(
                        model=ep.model_name,
                        max_tokens=self.max_tokens,
                        system=system_prompt,
                        messages=messages,
                        tools=self.tools.definitions,
                    )
                ep.is_healthy = True
                ep.error_count = 0
                ep._cooldown_until = 0.0
                self._last_error_kind = None
                return res
            except Exception as exc:
                last_exc = exc
                ep.error_count += 1
                status, retry_after, kind, safe_msg = _parse_err_info(exc)
                last_kind = kind
                _log.error(
                    f"LLM Error | provider={ep.provider} | model={ep.model_name} | "
                    f"status={status} | retry_after={retry_after} | err={safe_msg}"
                )
                if kind == "invalid_key" or status in (404, 413):
                    ep.is_healthy = False
                    ep._cooldown_until = time.monotonic() + 300.0
                elif status == 400 and "tool_use_failed" in safe_msg:
                    # Immediate retry once without blacklisting
                    try:
                        return self._call_openai_api(ep.client, ep.model_name, system_prompt, messages)
                    except Exception:
                        pass
                elif kind == "rate_limit":
                    cd = min(max(retry_after or 12.0, 5.0), 300.0)
                    ep._cooldown_until = time.monotonic() + cd
                    if min_retry is None or cd < min_retry:
                        min_retry = cd
                elif kind in ("timeout", "network"):
                    ep._cooldown_until = time.monotonic() + 5.0

        # All models were limited: speak short filler so user isn't left in silence, wait briefly, retry best
        if last_kind == "rate_limit" and endpoints:
            cb = getattr(self, "_stream_chunk_cb", None)
            if cb:
                try:
                    cb("एक मिनट।")
                except Exception:
                    pass
            wait_s = min(max(min_retry or 3.0, 1.5), 8.0)
            time.sleep(wait_s)
            best = endpoints[-1]
            try:
                if best.is_openai:
                    res = self._call_openai_api(best.client, best.model_name, system_prompt, messages)
                    best._cooldown_until = 0.0
                    self._last_error_kind = None
                    return res
            except Exception as exc2:
                last_exc = exc2
                status2, ra2, kind2, sm2 = _parse_err_info(exc2)
                last_kind = kind2
                _log.error(f"LLM Error | provider={best.provider} | model={best.model_name} | status={status2} | retry_after={ra2} | err={sm2}")

        self._last_error_kind = last_kind
        raise RuntimeError(f"All models failed ({last_kind}): {last_exc}")

    _ag.AutonomousAgent._create_message = _smart_create_message

    _orig_run_loop = _ag.AutonomousAgent._run_loop
    def _clear_error_run_loop(self, system_prompt, messages, steps):
        res = _orig_run_loop(self, system_prompt, messages, steps)
        if isinstance(res, str) and "AI service se abhi connection nahi ban paaya" in res:
            k = getattr(self, "_last_error_kind", None)
            if k == "rate_limit":
                return "एक मिनट रुकना, अभी AI पर limit लगी है। थोड़ी देर में फिर बोलो।"
            if k == "invalid_key":
                return "API key invalid या expired लग रही है, settings चेक कर लेना।"
            if k == "timeout":
                return "AI server से जवाब आने में ज़्यादा वक्त लग रहा है, एक बार फिर बोलो।"
            if k == "network":
                return "Internet या AI server से connection नहीं बन पा रहा है।"
        return res
    _ag.AutonomousAgent._run_loop = _clear_error_run_loop

    # Log every LLM-invoked tool execution & duration (Stage 1)
    _orig_reg_exec = _reg.ToolRegistry.execute
    def _logged_reg_exec(self, name, args=None):
        _t0 = time.monotonic()
        _res = _orig_reg_exec(self, name, args)
        _ms = int((time.monotonic() - _t0) * 1000)
        _log.info(f"Tool Ran | tool={name} | ms={_ms}")
        return _res
    _reg.ToolRegistry.execute = _logged_reg_exec

    # Local Windows Vision fallback
    _orig_reg_init = _reg.ToolRegistry.__init__
    def _patched_reg_init(self, *args, **kwargs):
        _orig_reg_init(self, *args, **kwargs)
        if not getattr(self, "vision_client", None):
            self.vision_client = "local_windows_ocr"
            self.vision_model = "windows-ocr"
    _reg.ToolRegistry.__init__ = _patched_reg_init

    _orig_vision_desc = _reg.ToolRegistry._vision_describe
    def _local_vision_describe(self, prompt, b64=None):
        if getattr(self, "vision_client", None) != "local_windows_ocr":
            return _orig_vision_desc(self, prompt, b64)
        parts = []
        try:
            import win32gui
            wins = []
            fg = win32gui.GetForegroundWindow()
            fg_title = win32gui.GetWindowText(fg) if fg else ""
            if fg_title:
                parts.append(f"Active Window: {fg_title}")
            def _enum(hwnd, _):
                if win32gui.IsWindowVisible(hwnd):
                    t = win32gui.GetWindowText(hwnd).strip()
                    if t:
                        l, top, r, bot = win32gui.GetWindowRect(hwnd)
                        if r - l > 40 and bot - top > 40:
                            wins.append(f"- {t} [{l},{top}..{r},{bot}]")
            win32gui.EnumWindows(_enum, None)
            if wins:
                parts.append("Visible Windows:\n" + "\n".join(wins[:12]))
        except Exception:
            pass
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab()
            parts.append(f"Screen Size: {img.width}x{img.height}")
            tmp = tempfile.mktemp(suffix=".png")
            img.save(tmp)
            ps = (
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime\n"
                "$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]\n"
                "$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]\n"
                "$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]\n"
                "function Await($op, $type) {\n"
                "  $m = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod } | Select-Object -First 1\n"
                "  $m.MakeGenericMethod($type).Invoke($null, @($op)).GetAwaiter().GetResult()\n"
                "}\n"
                f"$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{tmp}')) ([Windows.Storage.StorageFile])\n"
                "$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])\n"
                "$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])\n"
                "$bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])\n"
                "$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()\n"
                "$res = Await ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])\n"
                "foreach ($line in $res.Lines) {\n"
                "  $w = @($line.Words)[0].BoundingRect\n"
                "  if ($w) { Write-Output \"$([int]($w.X + $w.Width/2)),$([int]($w.Y + $w.Height/2)): $($line.Text)\" }\n"
                "}\n"
            )
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=8)
            try:
                os.remove(tmp)
            except Exception:
                pass
            ocr_lines = [ln for ln in r.stdout.strip().splitlines() if ln.strip()]
            if ocr_lines:
                parts.append("Screen Text (x,y: text):\n" + "\n".join(ocr_lines[:60]))
        except Exception as e:
            parts.append(f"OCR note: {e}")
        return "\n\n".join(parts) if parts else "could not capture screen"
    _reg.ToolRegistry._vision_describe = _local_vision_describe
except Exception:
    pass

# 4. Persistent Memory across restarts (lightweight, secret-guarded, no background file lock contention)
try:
    import aisha.core.memory as _mem

    _SECRET_RE = re.compile(r"(gsk_[A-Za-z0-9]{10,}|sk_[A-Za-z0-9]{10,}|sk-[A-Za-z0-9]{10,}|api[_\s-]?key|password\s*[:=]|bearer\s+[A-Za-z0-9._-]{10,})", re.IGNORECASE)
    _HI_NAME_RE = re.compile(r"(?:मेरा नाम|मुझे)\s+([^\s,।.!?]{2,20})\s+(?:है|कहते|बोलो)", re.UNICODE)
    _FACT_TRIGGERS = (
        "याद रख", "remember", "मेरा ", "मैं ", "my ", "i am ", "i'm ", "i work",
        "i study", "i like", "मुझे पसंद", "पसंद है", "नहीं पसंद", "correction",
        "नहीं,", "actually", "exam", "project", "पढ़", "काम कर",
    )
    _ERR_PHRASES = ("connection nahi ban paaya", "limit लगी है", "API key invalid", "connection नहीं बन पा रहा")

    # Problem 4: Do NOT duplicate recent turns in get_context_string (passed once as conversation_history)
    _orig_get_ctx = _mem.get_context_string
    def _rich_get_context_string(memory):
        base = _orig_get_ctx(memory)
        sums = memory.get("conversation_summaries") or []
        if sums:
            return (base + "\nEarlier summary: " + str(sums[-1])[:220]).strip()
        return base
    _mem.get_context_string = _rich_get_context_string

    _orig_update_conv = _mem.update_from_conversation
    def _rich_update_from_conversation(memory, user_msg, assistant_msg):
        u = str(user_msg or "").strip()
        a = str(assistant_msg or "").strip()
        if not u or _SECRET_RE.search(u) or _SECRET_RE.search(a):
            return
        if any(ep in a for ep in _ERR_PHRASES):
            return
        m_hi = _HI_NAME_RE.search(u)
        if m_hi:
            cand = m_hi.group(1).strip(".,!?।")
            if len(cand) >= 2 and cand not in ("क्या", "कौन", "नहीं"):
                memory["user_name"] = cand
        u_low = u.lower()
        if 8 <= len(u) <= 220 and any(t in u_low for t in _FACT_TRIGGERS):
            facts = memory.setdefault("facts", [])
            if not any(u.casefold() == str(f).casefold() for f in facts):
                facts.append(u)
                if len(facts) > 15:
                    del facts[:-15]
        _orig_update_conv(memory, u, a)
    _mem.update_from_conversation = _rich_update_from_conversation
except Exception:
    pass

# 5. Rebrand GUI ("AISHA" / "Aisha" -> "LUMA" / "Luma")
try:
    import aisha.ui.gui as _gui

    def _rebrand_text(s):
        if not isinstance(s, str):
            return s
        return s.replace("AISHA", "LUMA").replace("Aisha", "Luma").replace("aisha", "luma")

    _orig_card_build = _gui.AishaCard._build_ui
    def _luma_card_build(self):
        _orig_card_build(self)
        self.setWindowTitle("Luma")
        for lbl in self.findChildren(_gui.QLabel):
            t = lbl.text()
            if "AISHA" in t or "Aisha" in t:
                lbl.setText(_rebrand_text(t))
        if hasattr(self, "copy_btn"):
            self.copy_btn.setToolTip("Copy Luma's reply")
    _gui.AishaCard._build_ui = _luma_card_build

    _orig_on_state = _gui.AishaCard.on_state_changed
    def _luma_on_state(self, state):
        _orig_on_state(self, state)
        if hasattr(self, "status_label"):
            t = self.status_label.text()
            if "Aisha" in t or "AISHA" in t:
                self.status_label.setText(_rebrand_text(t))
    _gui.AishaCard.on_state_changed = _luma_on_state

    _orig_on_reply = _gui.AishaCard.on_aisha_reply
    def _luma_on_reply(self, text):
        _orig_on_reply(self, text)
        if hasattr(self, "reply_role_label"):
            self.reply_role_label.setText("LUMA")
    _gui.AishaCard.on_aisha_reply = _luma_on_reply

    _orig_tray_init = _gui.AishaTray.__init__
    def _luma_tray_init(self, card, app):
        _orig_tray_init(self, card, app)
        self.setToolTip("🌸 Luma AI")
    _gui.AishaTray.__init__ = _luma_tray_init

    _orig_tray_menu = _gui.AishaTray._build_menu
    def _luma_tray_menu(self):
        _orig_tray_menu(self)
        menu = self.contextMenu()
        if menu:
            for act in menu.actions():
                t = act.text()
                if "Aisha" in t or "AISHA" in t:
                    act.setText(_rebrand_text(t))
    _gui.AishaTray._build_menu = _luma_tray_menu
except Exception:
    pass

_USE_ELEVENLABS = (os.getenv("USE_ELEVENLABS", "0").strip() == "1")
if not _USE_ELEVENLABS and not (os.environ.get("ELEVEN_LAB") or "").strip():
    os.environ["ELEVEN_LAB"] = "local-sherpa-onnx"

import aisha.app as _app
try:
    _app.mem = _mem
except Exception:
    pass

# 6. Persona & Wake Words -> Luma
_app.AISHA_SYSTEM_PROMPT = (
    "Tu Luma hai — 22 saal ki lively Indian ladki jo user ke Windows PC par rehti hai aur uski close dost hai.\n"
    "- Hamesha feminine Hindi verbs use kar (करती हूँ, बताती हूँ, करूँगी); NEVER masculine.\n"
    "- Hindi words Devanagari mein likh; app/tech names Latin mein. No emojis, brackets, or markdown.\n"
    "- Jawab chhota aur natural rakh (1-3 sentences).\n"
    "- PC task ke liye PEHLE tool call kar, phir short mein confirm kar."
)
_app.WAKE_WORDS = [
    "luma", "hey luma", "suno luma", "ok luma", "hello luma",
    "लूमा", "हे लूमा", "सुनो लूमा", "हेलो लूमा",
]
_app.DEFAULT_SILENCE_THRESHOLD = 0.015
_app.SILENCE_DURATION_LIMIT = 0.35  # Problem 1: fast 0.35s end-of-speech wait

_LLM_LOCK = threading.Lock()
_FREE_ELEVEN_VOICE = "cgSgspJ2msm6clMCkdW9"

_USE_ELEVENLABS = (os.getenv("USE_ELEVENLABS", "0").strip() == "1")
_LOCAL_VOICE = None
if not _USE_ELEVENLABS:
    try:
        from luma_addons.local_voice import LocalVoiceEngine
        _LOCAL_VOICE = LocalVoiceEngine(_ROOT_DIR, _log)
    except Exception as _lv_err:
        _log.error(f"LocalVoiceEngine init failed: {_lv_err}")

_orig_assistant_init = _app.AishaAssistant.__init__
def _luma_assistant_init(self, *args, **kwargs):
    _injected_dummy_eleven = False
    if not _USE_ELEVENLABS and not (os.environ.get("ELEVEN_LAB") or "").strip():
        os.environ["ELEVEN_LAB"] = "local-sherpa-onnx"
        _injected_dummy_eleven = True
    try:
        _orig_assistant_init(self, *args, **kwargs)
    finally:
        if _injected_dummy_eleven:
            os.environ.pop("ELEVEN_LAB", None)
    self._tts_rms = 0.0
    self._barge_in_audio = []
    self._last_query_text = ""
    self._last_query_ts = 0.0
    self._eleven_tts_disabled = not _USE_ELEVENLABS
    self._local_voice = _LOCAL_VOICE
    if not _USE_ELEVENLABS:
        # ElevenLabs disabled by default — local sherpa-onnx handles STT & TTS
        self.eleven_client = None
    try:
        hist = (self.memory or {}).get("conversation_history") or []
        for h in hist[-2:]:
            u, a = h.get("user", ""), h.get("assistant", "")
            if u and a and not any(ep in a for ep in ("connection nahi ban paaya", "limit लगी है")):
                self.session_history.append({"user": u, "assistant": a})
    except Exception:
        pass
_app.AishaAssistant.__init__ = _luma_assistant_init

def _play_pcm_samples(self, data, sr):
    import traceback
    import numpy as np, sounddevice as sd
    if data is None or len(data) == 0:
        return False
    try:
        if data.ndim > 1:
            data = np.mean(data, axis=1)
        sd.play(data, sr)
        _app.log.info(f"TTS playback started (samples={len(data)}, sr={sr})")
        total_dur = len(data) / float(sr) if sr else 0.0
        t_play = time.monotonic()
        step = max(1, int(sr * 0.05))
        while True:
            if getattr(self, "_interruption_requested", None) and self._interruption_requested.is_set():
                sd.stop()
                _app.log.info("TTS playback interrupted")
                break
            elapsed = time.monotonic() - t_play
            if elapsed >= total_dur + 0.08:
                break
            idx = min(len(data), int(elapsed * sr))
            chunk = data[idx:idx + step]
            rms = float(np.sqrt(np.mean(chunk ** 2))) if len(chunk) else 0.0
            self._tts_rms = rms
            try:
                from aisha.ui.gui import SIGNALS
                SIGNALS.audio_level.emit(min(1.0, rms * 5.0))
            except Exception:
                pass
            time.sleep(0.04)
        _app.log.info("TTS playback finished")
        return True
    except Exception:
        _app.log.error(f"TTS PCM playback error:\n{traceback.format_exc()}")
        return False
    finally:
        self._tts_rms = 0.0
        try:
            from aisha.ui.gui import SIGNALS
            SIGNALS.audio_level.emit(0.0)
        except Exception:
            pass

_app.AishaAssistant._play_pcm_samples = _play_pcm_samples
_orig_play_bytes = _app.AishaAssistant._play_audio_bytes
def _tracked_play_bytes(self, audio_bytes):
    import traceback
    import numpy as np, sounddevice as sd, soundfile as sf
    if not audio_bytes:
        return False
    try:
        try:
            data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32", format="MP3")
        except Exception:
            data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32")
        if data.ndim > 1:
            data = np.mean(data, axis=1)
        _app.log.info(f"TTS decode ok: bytes={len(audio_bytes)} samples={len(data)} sr={sr}")
        sd.play(data, sr)
        _app.log.info("TTS playback started")
        total_dur = len(data) / float(sr) if sr else 0.0
        t_play = time.monotonic()
        step = max(1, int(sr * 0.05))
        while True:
            if getattr(self, "_interruption_requested", None) and self._interruption_requested.is_set():
                sd.stop()
                _app.log.info("TTS playback interrupted")
                break
            elapsed = time.monotonic() - t_play
            if elapsed >= total_dur + 0.08:
                break
            idx = min(len(data), int(elapsed * sr))
            chunk = data[idx:idx + step]
            rms = float(np.sqrt(np.mean(chunk ** 2))) if len(chunk) else 0.0
            self._tts_rms = rms
            try:
                from aisha.ui.gui import SIGNALS
                SIGNALS.audio_level.emit(min(1.0, rms * 5.0))
            except Exception:
                pass
            time.sleep(0.04)
        _app.log.info("TTS playback finished")
        return True
    except Exception:
        _app.log.error(f"TTS in-memory playback error:\n{traceback.format_exc()}")
        try:
            _app.log.info("TTS falling back to _orig_play_bytes")
            _orig_play_bytes(self, audio_bytes)
            return True
        except Exception:
            _app.log.error(f"TTS _orig_play_bytes fallback error:\n{traceback.format_exc()}")
            return False
    finally:
        self._tts_rms = 0.0
        try:
            from aisha.ui.gui import SIGNALS
            SIGNALS.audio_level.emit(0.0)
        except Exception:
            pass
_app.AishaAssistant._play_audio_bytes = _tracked_play_bytes

# Problem 1 & 6: 100ms blocksize for exact 0.35s silence wait + barge-in while speaking OR thinking
def _continuous_loop_with_barge_in(self, idle_timeout=600):
    import numpy as np, sounddevice as sd
    if idle_timeout == 30:
        idle_timeout = 600
    last_activity = time.monotonic()
    vad_block = 1600  # 100ms at 16kHz
    while self.is_running:
        if time.monotonic() - last_activity > idle_timeout:
            break
        try:
            with sd.InputStream(
                samplerate=_app.SAMPLE_RATE, channels=1, dtype="float32", blocksize=vad_block
            ) as stream:
                while self.is_running:
                    if time.monotonic() - last_activity > idle_timeout:
                        return
                    if getattr(self, "listener_pause", None) and self.listener_pause.is_set():
                        time.sleep(0.1)
                        continue
                    data, _ = stream.read(vad_block)
                    chunk = data.flatten()
                    rms = float(np.sqrt(np.mean(chunk ** 2)))
                    peak = float(np.max(np.abs(chunk)))

                    # Barge-in during BOTH speaking AND thinking (LLM generating)
                    if self.is_speaking or getattr(self, "_is_thinking", False):
                        tts_rms = float(getattr(self, "_tts_rms", 0.0))
                        vad_thresh = max(self.silence_threshold * 2.4, tts_rms * 1.45, 0.032)
                        zcr = float(np.mean(np.abs(np.diff(np.signbit(chunk))))) if len(chunk) > 1 else 0.0
                        if rms > vad_thresh and peak > 0.06 and 0.03 <= zcr <= 0.45:
                            hits = getattr(self, "_vad_hits", 0) + 1
                            self._vad_hits = hits
                            self._barge_in_audio.append(chunk)
                            if hits >= 3:  # ~300ms continuous real speech
                                self._interruption_requested.set()
                                try:
                                    sd.stop()
                                except Exception:
                                    pass
                                audio_chunks = list(self._barge_in_audio)
                                self._barge_in_audio = []
                                self._vad_hits = 0
                                t_wait = time.monotonic()
                                while (self.is_speaking or getattr(self, "_is_thinking", False)) and (time.monotonic() - t_wait) < 1.0:
                                    time.sleep(0.02)
                                silent_chunks = 0
                                max_chunks = int(_app.MAX_RECORD_SECONDS * _app.SAMPLE_RATE / vad_block)
                                max_silent = max(2, int(_app.SILENCE_DURATION_LIMIT * _app.SAMPLE_RATE / vad_block))
                                t_sil = None
                                while self.is_running and len(audio_chunks) < max_chunks:
                                    d2, _ = stream.read(vad_block)
                                    c2 = d2.flatten()
                                    audio_chunks.append(c2)
                                    r2 = float(np.sqrt(np.mean(c2 ** 2)))
                                    if r2 < self.silence_threshold:
                                        if t_sil is None:
                                            t_sil = time.monotonic()
                                        silent_chunks += 1
                                        if silent_chunks >= max_silent:
                                            break
                                    else:
                                        t_sil = None
                                        silent_chunks = 0
                                self._last_silence_wait_ms = int((time.monotonic() - t_sil) * 1000) if t_sil else int(_app.SILENCE_DURATION_LIMIT * 1000)
                                full_audio = np.concatenate(audio_chunks)
                                text = self.transcribe_audio(full_audio)
                                if text:
                                    last_activity = time.monotonic()
                                    threading.Thread(target=self.process_query, args=(text,), daemon=True, name="LumaQuery").start()
                                break
                        else:
                            self._vad_hits = 0
                            self._barge_in_audio = []
                        continue

                    self._vad_hits = 0
                    self._barge_in_audio = []
                    try:
                        from aisha.ui.gui import SIGNALS
                        SIGNALS.audio_level.emit(min(1.0, rms * 8.0))
                    except Exception:
                        pass

                    if rms > self.silence_threshold:
                        audio_chunks = [chunk]
                        silent_chunks = 0
                        max_chunks = int(_app.MAX_RECORD_SECONDS * _app.SAMPLE_RATE / vad_block)
                        max_silent = max(2, int(_app.SILENCE_DURATION_LIMIT * _app.SAMPLE_RATE / vad_block))
                        t_sil = None
                        while self.is_running and len(audio_chunks) < max_chunks:
                            if self.is_speaking or getattr(self, "_is_thinking", False):
                                break
                            d2, _ = stream.read(vad_block)
                            c2 = d2.flatten()
                            audio_chunks.append(c2)
                            r2 = float(np.sqrt(np.mean(c2 ** 2)))
                            if r2 < self.silence_threshold:
                                if t_sil is None:
                                    t_sil = time.monotonic()
                                silent_chunks += 1
                                if silent_chunks >= max_silent:
                                    break
                            else:
                                t_sil = None
                                silent_chunks = 0
                        if not self.is_speaking and len(audio_chunks) >= 3:
                            self._last_silence_wait_ms = int((time.monotonic() - t_sil) * 1000) if t_sil else int(_app.SILENCE_DURATION_LIMIT * 1000)
                            full_audio = np.concatenate(audio_chunks)
                            text = self.transcribe_audio(full_audio)
                            if text:
                                last_activity = time.monotonic()
                                threading.Thread(target=self.process_query, args=(text,), daemon=True, name="LumaQuery").start()
        except Exception as e:
            _app.log.error(f"Audio stream error in conversation loop: {e}")
            time.sleep(0.8)

_app.AishaAssistant.continuous_conversation_loop = _continuous_loop_with_barge_in

_orig_run = _app.AishaAssistant.run
def _continuous_run(self, idle_timeout=30):
    if idle_timeout == 30:
        idle_timeout = 600
    return _orig_run(self, idle_timeout=idle_timeout)
_app.AishaAssistant.run = _continuous_run

# Fast Direct Command Router (no LLM, no visible CMD) + Serialized LLM Lock
_KNOWN_APPS = {
    "chrome": "chrome", "google chrome": "chrome", "क्रोम": "chrome",
    "notepad": "notepad", "नोटपैड": "notepad",
    "calculator": "calc", "calc": "calc", "कैलकुलेटर": "calc",
    "youtube": "youtube", "यूट्यूब": "youtube",
    "spotify": "spotify", "स्पॉटिफाई": "spotify",
    "vs code": "code", "vscode": "code", "code": "code",
    "paint": "mspaint", "settings": "ms-settings:", "सेटिंग्स": "ms-settings:",
    "explorer": "explorer", "file explorer": "explorer", "whatsapp": "whatsapp",
}
_KNOWN_FOLDERS = {
    "downloads": "downloads", "download": "downloads", "डाउनलोड": "downloads",
    "documents": "documents", "document": "documents", "डॉक्यूमेंट्स": "documents",
    "desktop": "desktop", "डेस्कटॉप": "desktop",
    "pictures": "pictures", "music": "music", "videos": "videos",
}

def _try_fast_command(self, query):
    q = re.sub(r"^(?:hey|ok|suno|hello|लूमा|luma)[,\s]+", "", query.strip(), flags=re.IGNORECASE).strip("।.!? ")
    ql = q.lower()
    import aisha.system.actions as _act

    if re.search(r"\b(time|kitne baje|kya baj|samay)\b|समय|बजे|टाइम", ql):
        from datetime import datetime
        now = datetime.now().strftime("%I:%M %p").lstrip("0")
        return f"अभी {now} हो रहे हैं।"
    if re.search(r"\b(date|aaj ki tarikh|kaun sa din)\b|तारीख|तारीख़", ql):
        from datetime import datetime
        return f"आज {datetime.now().strftime('%d %B %Y')} है।"

    if re.search(r"\bmute\b|म्यूट", ql) and "unmute" not in ql:
        _act.execute_action({"action": "mute", "target": ""})
        return "आवाज़ म्यूट कर दी है।"
    if "unmute" in ql or "अनम्यूट" in ql:
        _act.execute_action({"action": "mute", "target": ""})
        return "आवाज़ अनम्यूट कर दी है।"
    m_vol = re.search(r"(?:volume|आवाज़|आवाज).*?(\d{1,3})", ql)
    if m_vol:
        lvl = max(0, min(100, int(m_vol.group(1))))
        _act.execute_action({"action": "set_volume", "target": str(lvl)})
        return f"आवाज़ {lvl} percent पर सेट कर दी है।"
    if re.search(r"(?:volume|आवाज़|आवाज).*(?:up|badhao|tej|ज्यादा|बढ़ा)|(?:badhao|tej).*volume", ql):
        _act.execute_action({"action": "volume_up", "target": ""})
        return "आवाज़ बढ़ा दी है।"
    if re.search(r"(?:volume|आवाज़|आवाज).*(?:down|kam|dhire|कम|घटा)|(?:kam).*volume", ql):
        _act.execute_action({"action": "volume_down", "target": ""})
        return "आवाज़ कम कर दी है।"

    if re.search(r"\bscreenshot\b|स्क्रीनशॉट", ql):
        self.agent.tools.execute("inspect_screen", {"save_screenshot": True})
        return "स्क्रीनशॉट ले लिया है।"

    m_open = re.match(r"^(?:open|launch|start|खोलो|खोल|चलाओ)\s+(.+)$", ql) or re.match(r"^(.+?)\s+(?:open|kholo|khol|khol do|open karo|chalu karo|खोलो|खोल दो|चलाओ)$", ql)
    if m_open:
        target = m_open.group(1).strip("।.!? ")
        if target in _KNOWN_FOLDERS:
            _act.execute_action({"action": "open_folder", "target": _KNOWN_FOLDERS[target]})
            return f"ठीक है, {target} फ़ोल्डर खोल दिया है।"
        if target in _KNOWN_APPS:
            app_id = _KNOWN_APPS[target]
            if app_id == "youtube":
                import webbrowser
                webbrowser.open("https://www.youtube.com")
            else:
                _act.execute_action({"action": "open_app", "target": app_id})
            return f"ठीक है, {target} खोल दिया है।"

    m_close = re.match(r"^(?:close|बंद करो|बंद कर)\s+(.+)$", ql) or re.match(r"^(.+?)\s+(?:close|band karo|band kar|close karo|बंद करो|बंद कर दो)$", ql)
    if m_close:
        target = m_close.group(1).strip("।.!? ")
        if target in _KNOWN_APPS:
            _act.execute_action({"action": "close_app", "target": _KNOWN_APPS[target]})
            return f"ठीक है, {target} बंद कर दिया है।"

    # 6. Quick YouTube song / video playback (0ms, no LLM)
    m_yt = re.match(r"^(?:youtube\s+(?:par|pe)\s+)?(.+?)\s+(?:gaana|gana|song|video)?\s*(?:bajao|baja do|chalao|chala do|play karo|play kar)\s*(?:youtube\s+(?:par|pe))?$", ql)
    if m_yt and len(m_yt.group(1).strip()) > 1:
        song = re.sub(r"\b(koi|ek|naya|new|wala|ka|ki|ke|gaana|gana|song|youtube|par|pe)\b", " ", m_yt.group(1)).strip()
        song = re.sub(r"\s+", " ", song) or m_yt.group(1).strip()
        import webbrowser, urllib.parse
        webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote(song))
        return f"ठीक है, {song} YouTube पर खोल दिया है।"

    m_search = re.match(r"^(?:google par|google pe|web par)?\s*(.+?)\s+(?:search karo|search kar|dhundho|खोजो)$", ql)
    if m_search and len(m_search.group(1)) > 1:
        q_term = m_search.group(1).strip()
        import webbrowser, urllib.parse
        webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote(q_term))
        return f"ठीक है, {q_term} search कर रही हूँ।"

    return None

# Initialize Jarvis-level addons (Stages 1-5)
_DIRECT_REG = None
_SKILLS_MGR = None
_MACRO_MGR = None
_DOC_RAG = None
_SUBAGENT_MOD = None
_ROUTE_DIRECT_FN = None
try:
    from luma_addons.tool_router import UnifiedToolRegistry, route_direct_command
    from luma_addons.skills_loader import SkillsManager
    from luma_addons.macros import MacroManager
    from luma_addons.doc_rag import DocumentRAG
    from luma_addons import subagent as _sub_mod

    _DIRECT_REG = UnifiedToolRegistry(_log)
    _ROUTE_DIRECT_FN = route_direct_command
    _SKILLS_MGR = SkillsManager(_ROOT_DIR)
    _MACRO_MGR = MacroManager(_ROOT_DIR, _DIRECT_REG, _log)
    _DOC_RAG = DocumentRAG(_ROOT_DIR, _log)
    _SUBAGENT_MOD = _sub_mod
    _log.info(f"Addons ready | skills={len(_SKILLS_MGR.index)} | macros={len(_MACRO_MGR.macros)}")
except Exception as _addon_err:
    _log.warning(f"Addons init note: {_addon_err}")

_orig_process_query = _app.AishaAssistant.process_query
def _serialized_process_query(self, query):
    q = str(query or "").strip()
    if not q:
        return
    now = time.monotonic()
    if q.casefold() == getattr(self, "_last_query_text", "").casefold() and (now - getattr(self, "_last_query_ts", 0.0)) < 2.5:
        return
    self._last_query_text = q
    self._last_query_ts = now

    # Stage 3: Voice Macros
    fast_reply = None
    if _MACRO_MGR:
        try:
            fast_reply = _MACRO_MGR.handle_voice(q, self)
        except Exception:
            fast_reply = None

    # Stage 1: Direct Unified Tool Registry (0 LLM calls, no CMD)
    if not fast_reply:
        try:
            if _ROUTE_DIRECT_FN and _DIRECT_REG:
                fast_reply = _ROUTE_DIRECT_FN(_DIRECT_REG, q, self)
            else:
                fast_reply = _try_fast_command(self, q)
        except Exception:
            fast_reply = None

    if fast_reply:
        _app.log.info(f"QUERY (FAST): {q}")
        try:
            from aisha.ui.gui import SIGNALS
            SIGNALS.user_speech.emit(q)
        except Exception:
            pass
        self.speak(fast_reply)
        self.session_history.append({"user": q, "assistant": fast_reply})
        try:
            _mem.update_from_conversation(self.memory, q, fast_reply)
        except Exception:
            pass
        return

    with _LLM_LOCK:
        if len(self.session_history) > 3:
            self.session_history = self.session_history[-3:]

        ctx = _mem.get_context_string(self.memory) if hasattr(_mem, "get_context_string") else ""
        # Problem 4: Only load skills line when a skill might match (not on every chat turn)
        skill_ctx = ""
        if _SKILLS_MGR:
            sk_name, sk_body = _SKILLS_MGR.match_and_load(q)
            if sk_body:
                _app.log.info(f"Skill matched: {sk_name}")
                skill_ctx = f"\n<active_skill name='{sk_name}'>\n{sk_body}\n</active_skill>"
            elif any(k in q.lower() for k in ("skill", "study", "cleanup", "summary", "briefing")):
                sk_line = _SKILLS_MGR.get_summary_line()
                if sk_line:
                    skill_ctx = f"\n{sk_line}"

        doc_ctx = ""
        if _DOC_RAG and _DOC_RAG.is_doc_query(q):
            doc_ctx = _DOC_RAG.build_context_snippet(q)

        sys_p = _app.AISHA_SYSTEM_PROMPT + ("\n" + ctx if ctx else "") + skill_ctx + doc_ctx

        # Stage 5: Sub-agent only for genuinely big multi-step tasks
        if _SUBAGENT_MOD and _SUBAGENT_MOD.is_big_task(q):
            try:
                from aisha.ui.gui import SIGNALS
                SIGNALS.user_speech.emit(q)
                SIGNALS.state_changed.emit("thinking")
            except Exception:
                pass
            big_reply = _SUBAGENT_MOD.run_big_task(self, q, sys_p, self.speak, _app.log)
            if big_reply:
                self.speak(big_reply)
                self.session_history.append({"user": q, "assistant": big_reply})
                try:
                    _mem.update_from_conversation(self.memory, q, big_reply)
                except Exception:
                    pass
            return

        # True streaming path: speak chunks as LLM tokens arrive (local sherpa-onnx TTS or optional ElevenLabs)
        if getattr(self, "text_only", False) or (not getattr(self, "_local_voice", None) and not getattr(self, "eleven_client", None)):
            return _orig_process_query(self, q)

        t_start = time.monotonic()
        self._interruption_requested.clear()
        self._stream_ttfa_ms = None
        chunk_q = queue.Queue()
        audio_q = queue.Queue(maxsize=4)
        streamed_chunks = []

        def _synth_worker():
            preset = None
            if _USE_ELEVENLABS and hasattr(self, "_get_voice_preset"):
                try:
                    preset = self._get_voice_preset(q)
                except Exception:
                    preset = None
            try:
                while True:
                    item = chunk_q.get()
                    if item is None:
                        break
                    if self._interruption_requested.is_set():
                        continue
                    if getattr(self, "_local_voice", None) and not _USE_ELEVENLABS:
                        try:
                            clean_c = _app.clean_text_for_speech(item).strip()
                            samples, sr, syn_ms = self._local_voice.synthesize(clean_c, speed=1.05)
                            _app.log.info(f"TTS local synth: chars={len(clean_c)} samples={len(samples) if samples is not None else 0} ms={syn_ms}")
                            audio_q.put((item, ("pcm", samples, sr) if samples is not None and len(samples) > 0 else None))
                        except Exception as _se:
                            _app.log.error(f"Local TTS synth error: {_se}")
                            audio_q.put((item, None))
                    else:
                        audio = self._synthesize_elevenlabs_audio(item, voice_preset=preset)
                        _app.log.info(f"TTS chunk synthesized: chars={len(item)} bytes={len(audio) if audio else 0}")
                        audio_q.put((item, ("mp3", audio) if audio else None))
            except Exception as _sw_err:
                _app.log.error(f"LumaStreamSynth worker error: {_sw_err}")
            finally:
                audio_q.put(None)

        def _play_worker():
            self.is_speaking = True
            try:
                from aisha.ui.gui import SIGNALS
                SIGNALS.state_changed.emit("speaking")
            except Exception:
                pass
            try:
                while True:
                    item = audio_q.get()
                    if item is None:
                        break
                    if self._interruption_requested.is_set():
                        continue
                    txt_c, payload = item
                    if self._stream_ttfa_ms is None:
                        self._stream_ttfa_ms = int((time.monotonic() - t_start) * 1000)
                    played = False
                    if payload:
                        if payload[0] == "pcm":
                            played = bool(self._play_pcm_samples(payload[1], payload[2]))
                        else:
                            played = bool(self._play_audio_bytes(payload[1]))
                    if not played:
                        _app.log.info(f"TTS using SAPI fallback for chunk ({len(txt_c)} chars)")
                        _sapi_speak(txt_c)
            finally:
                self.is_speaking = False
                try:
                    from aisha.ui.gui import SIGNALS
                    SIGNALS.state_changed.emit("listening")
                except Exception:
                    pass

        t_syn = threading.Thread(target=_synth_worker, daemon=True, name="LumaStreamSynth")
        t_ply = threading.Thread(target=_play_worker, daemon=True, name="LumaStreamPlay")
        t_syn.start()
        t_ply.start()

        def _on_chunk(chunk_txt):
            if self._interruption_requested.is_set():
                return
            _app.log.info(f"TTS chunk queued: chars={len(chunk_txt)}")
            streamed_chunks.append(chunk_txt)
            chunk_q.put(chunk_txt)

        try:
            _app.log.info(f"QUERY: {q}")
            try:
                from aisha.ui.gui import SIGNALS
                SIGNALS.user_speech.emit(q)
                SIGNALS.state_changed.emit("thinking")
            except Exception:
                pass
            self._is_thinking = True
            self.agent._stream_chunk_cb = _on_chunk
            self.agent._stream_interrupt_ev = self._interruption_requested
            self.agent._stream_spoken_chars = 0
            reply = self.agent.run_task(q, system_prompt=sys_p, conversation_history=self.session_history[-3:])
            reply = _app.strip_leading_interjection(_app.fix_hindi_grammar(_app.strip_llm_garbage(str(reply or ""))))
        finally:
            self._is_thinking = False
            self.agent._stream_chunk_cb = None
            self.agent._stream_interrupt_ev = None
            chunk_q.put(None)
            t_syn.join(timeout=15)
            t_ply.join(timeout=30)

        total_ms = int((time.monotonic() - t_start) * 1000)
        ttft_ms = getattr(self.agent, "_stream_ttft_ms", None)
        ttfa_ms = self._stream_ttfa_ms
        sil_ms = getattr(self, "_last_silence_wait_ms", 350)
        stt_ms = getattr(self, "_last_stt_ms", 0)
        tools_sent = getattr(self.agent, "_last_tools_sent", 0)
        approx_tok = getattr(self.agent, "_last_approx_tokens", 0)
        _app.log.info(
            f"Turn Timings | silence_wait_ms={sil_ms} | stt_ms={stt_ms} | "
            f"ttft_ms={ttft_ms} | ttfa_ms={ttfa_ms} | total_ms={total_ms} | "
            f"tools_sent={tools_sent} | approx_tokens={approx_tok}"
        )

        # If interrupted, clear any leftover queued items and do not resume
        if self._interruption_requested.is_set():
            while not chunk_q.empty():
                try:
                    chunk_q.get_nowait()
                except Exception:
                    break
            while not audio_q.empty():
                try:
                    audio_q.get_nowait()
                except Exception:
                    break
            return

        # If reply wasn't streamed (e.g. fast error string), speak it normally
        if reply and not streamed_chunks:
            self.speak(reply)
        elif reply:
            _app.log.info(f"SPEAK: {reply}")
            try:
                from aisha.ui.gui import SIGNALS
                SIGNALS.aisha_reply.emit(reply)
            except Exception:
                pass

        if reply:
            self.session_history.append({"user": q, "assistant": reply})
            try:
                _mem.update_from_conversation(self.memory, q, reply)
            except Exception:
                pass

_app.AishaAssistant.process_query = _serialized_process_query

# Accurate Hindi/Hinglish/English STT + noise/filler guard
_NOISE_SCRIPT_RE = re.compile(r"[\u0400-\u04FF\u4e00-\u9fff\u3040-\u30ff\u0C00-\u0C7F]+")
_TINY_FILLERS = {"हम्म", "हम", "अ", "उम", "hmm", "hm", "uh", "um", "ah"}

def _accurate_transcribe(self, audio_data):
    try:
        import numpy as np
        if audio_data is None or len(audio_data) < int(_app.SAMPLE_RATE * 0.40):
            return ""
        arr = np.asarray(audio_data, dtype=np.float32).flatten()
        peak = float(np.max(np.abs(arr)))
        rms = float(np.sqrt(np.mean(arr ** 2)))
        if peak < 0.03 or rms < getattr(self, "silence_threshold", 0.015) * 0.8:
            return ""
        if 0.03 <= peak < 0.6:
            arr = np.clip(arr * (0.75 / peak), -1.0, 1.0)

        txt = ""
        stt_ms = 0
        if getattr(self, "_local_voice", None) and not _USE_ELEVENLABS:
            txt, stt_ms = self._local_voice.transcribe(arr, _app.SAMPLE_RATE)
        elif getattr(self, "eleven_client", None):
            import soundfile as sf
            buf = io.BytesIO()
            sf.write(buf, arr, _app.SAMPLE_RATE, format="WAV", subtype="PCM_16")
            buf.seek(0)
            t0 = time.monotonic()
            resp = self.eleven_client.speech_to_text.convert(
                file=buf,
                model_id="scribe_v1",
                language_code="hin",
                tag_audio_events=False,
                keyterms=["Luma", "YouTube", "Chrome", "WhatsApp", "VS Code", "Open Code"],
            )
            txt = (getattr(resp, "text", None) or "").strip()
            stt_ms = int((time.monotonic() - t0) * 1000)
        else:
            _app.log.error("STT error: neither local sherpa-onnx nor ElevenLabs is available")
            return ""

        txt = re.sub(r"\[.*?\]|\(.*?\)", "", txt).strip()
        if not txt or _NOISE_SCRIPT_RE.search(txt):
            return ""
        clean_words = re.sub(r"[\W_]+", "", txt).lower()
        if len(clean_words) < 2:
            return ""
        if txt.strip("।.,!? ").lower() in _TINY_FILLERS and not self.agent.has_pending_confirmation:
            return ""
        self._last_stt_ms = stt_ms
        try:
            _app.log_latency("STT/sherpa-onnx" if not _USE_ELEVENLABS else "STT/ElevenLabs-Scribe", stt_ms, chars=len(txt))
        except Exception:
            pass
        return txt
    except Exception as e:
        _app.log.error(f"STT error: {e}")
        return ""

_app.AishaAssistant.transcribe_audio = _accurate_transcribe

# ElevenLabs 402 auto-switch to free voice + Windows SAPI fallback (never retry 402 per chunk)
def _sapi_speak(text):
    clean = _app.clean_text_for_speech(str(text or "")).strip()
    if not clean:
        return
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            for v in voice.GetVoices():
                desc = v.GetDescription().lower()
                if any(k in desc for k in ("kalpana", "heera", "zira", "hindi", "female")):
                    voice.Voice = v
                    break
            voice.Rate = 1
            voice.Speak(clean)
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        pass

_TTS_CACHE = {}
_orig_synth = _app.AishaAssistant._synthesize_elevenlabs_audio
def _safe_synth(self, *args, **kwargs):
    txt_key = str(args[0] if args else kwargs.get("text_chunk", "")).strip()
    if txt_key in _TTS_CACHE:
        return _TTS_CACHE[txt_key]
    if getattr(self, "_eleven_tts_disabled", False):
        self._tts_failed_this_turn = True
        return None
    try:
        audio = _orig_synth(self, *args, **kwargs)
        if audio:
            if len(txt_key) <= 60:
                if len(_TTS_CACHE) >= 32:
                    _TTS_CACHE.pop(next(iter(_TTS_CACHE)))
                _TTS_CACHE[txt_key] = audio
            return audio
    except Exception:
        pass
    if getattr(_app, "VOICE_ID", "") != _FREE_ELEVEN_VOICE:
        _app.VOICE_ID = _FREE_ELEVEN_VOICE
        _log.info(f"TTS voice switched to free ElevenLabs voice: {_FREE_ELEVEN_VOICE}")
        try:
            audio = _orig_synth(self, *args, **kwargs)
            if audio:
                return audio
        except Exception:
            pass
    self._eleven_tts_disabled = True
    self._tts_failed_this_turn = True
    _log.info("TTS falling back to Windows SAPI voice for this session.")
    return None
_app.AishaAssistant._synthesize_elevenlabs_audio = _safe_synth

_orig_speak = _app.AishaAssistant.speak
def _speak_with_fallback(self, text):
    if getattr(self, "text_only", False):
        return _orig_speak(self, text)
    if getattr(self, "_local_voice", None) and not _USE_ELEVENLABS:
        # Local sherpa-onnx speak() path (used for greetings, fast commands, and non-streamed replies)
        clean = _app.clean_text_for_speech(str(text or "")).strip()
        if not clean:
            return
        _app.log.info(f"SPEAK: {clean}")
        try:
            from aisha.ui.gui import SIGNALS
            SIGNALS.state_changed.emit("speaking")
            SIGNALS.aisha_reply.emit(clean)
        except Exception:
            pass
        self.is_speaking = True
        self._interruption_requested.clear()
        try:
            for chunk in _app.split_into_speech_sentences(clean):
                if self._interruption_requested.is_set():
                    break
                played = False
                try:
                    samples, sr, syn_ms = self._local_voice.synthesize(chunk, speed=1.05)
                    _app.log.info(f"TTS local synth: chars={len(chunk)} samples={len(samples) if samples is not None else 0} ms={syn_ms}")
                    if samples is not None and len(samples) > 0:
                        played = bool(self._play_pcm_samples(samples, sr))
                except Exception as _se:
                    _app.log.error(f"Local TTS error: {_se}")
                if not played and not self._interruption_requested.is_set():
                    _sapi_speak(chunk)
        finally:
            self.is_speaking = False
            try:
                from aisha.ui.gui import SIGNALS
                SIGNALS.state_changed.emit("listening")
            except Exception:
                pass
        return
    self._tts_failed_this_turn = False
    _orig_speak(self, text)
    if not getattr(self, "text_only", False) and (
        not getattr(self, "eleven_client", None) or getattr(self, "_tts_failed_this_turn", False)
    ):
        _sapi_speak(text)
_app.AishaAssistant.speak = _speak_with_fallback

if __name__ == "__main__":
    if _USE_ELEVENLABS:
        _log.info(f"TTS active voice: {_app.VOICE_ID} (model: {_app.MODEL_ID})")
    else:
        _log.info("TTS active voice: Local sherpa-onnx (hi_IN-priyamvada-medium)")
    _app.main()
