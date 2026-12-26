#!/usr/bin/env python3
"""free-voice: free, high-quality voiceovers with Google Gemini TTS.

Python standard library only (no pip installs). The API key is never printed.

Commands (run `python3 voice.py <command> -h` for details):
  say      make a voiceover from text (one request per script)
  voices   list the 200+ extra voices from the Google voice library
  design   create your own voice from a description (free, not counted)
  delete   delete one of your own voices
  default  set the default voice
  usage    show today's request counts per model
  board    build voices.html (a page with players to compare voices)
"""
import argparse, base64, datetime, html, io, json, os, re, shutil, subprocess, sys, time, wave
import urllib.error, urllib.parse, urllib.request

DIR = os.path.dirname(os.path.abspath(__file__))
API = "https://generativelanguage.googleapis.com/v1beta"
MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts",
          "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
DAILY_LIMIT, PER_MINUTE, MAX_WORDS = 10, 3, 1500
RATE = 24000  # Hz, mono, 16-bit


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- files
def load(name, default):
    try:
        with open(os.path.join(DIR, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(name, data):
    with open(os.path.join(DIR, name), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def config():
    c = {"default_voice": "Kore", "fallback_voice": "Kore", "models": MODELS,
         "daily_limit": DAILY_LIMIT, "per_minute": PER_MINUTE}
    c.update(load("config.json", {}))
    return c


# ---------------------------------------------------------------- API
class ApiError(Exception):
    def __init__(self, status, text):
        super().__init__(f"HTTP {status}: {text[:600]}")
        self.status, self.text = status, text


def get_key():
    """key.txt first, then env vars. Otherwise a placeholder: in cloud sessions the
    network proxy swaps in the real key that was saved in the environment."""
    try:
        with open(os.path.join(DIR, "key.txt"), encoding="utf-8") as f:
            k = f.read().strip()
        if k:
            return k
    except OSError:
        pass
    for v in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(v):
            return os.environ[v]
    return "key-supplied-by-network-proxy"


def call(method, path, body=None, timeout=900):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"x-goog-api-key": get_key(),
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode("utf-8", "replace"))
    except urllib.error.URLError as e:
        raise ApiError(0, str(e.reason))


def retry_seconds(text):
    """Wait time from a 429 answer: 'Please retry in 18h30m' or retryDelay '18s'."""
    m = re.search(r'"retryDelay"\s*:\s*"([\d.]+)s"', text)
    if m:
        return float(m.group(1))
    m = re.search(r"retry in\s+((?:\d+(?:\.\d+)?\s*[hms]\s*)+)", text, re.I)
    if m:
        units = {"h": 3600, "m": 60, "s": 1}
        return sum(float(n) * units[u.lower()]
                   for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*([hmsHMS])", m.group(1)))
    return None


# ---------------------------------------------------------------- WAV helpers
def pcm_to_wav(raw, rate=RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(raw)
    return buf.getvalue()


def wav_read(b):
    """-> (rate, pcm bytes). Tolerates odd headers."""
    try:
        with wave.open(io.BytesIO(b)) as w:
            return w.getframerate(), w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return RATE, b[44:]


def wav_join(wavs, gap=0.25):
    rate, pcm = wav_read(wavs[0])
    silence = b"\x00\x00" * int(rate * gap)
    for w in wavs[1:]:
        pcm += silence + wav_read(w)[1]
    return pcm_to_wav(pcm, rate)


def wav_trim(b, seconds):
    rate, pcm = wav_read(b)
    return pcm_to_wav(pcm[: int(rate * seconds) * 2], rate)


def wav_seconds(b):
    rate, pcm = wav_read(b)
    return len(pcm) / 2 / rate


def to_mp3(wav_path, mp3_path):
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    r = subprocess.run([ff, "-loglevel", "error", "-y", "-i", wav_path, "-codec:a", "libmp3lame",
                        "-q:a", "2", mp3_path], capture_output=True)
    return r.returncode == 0


# ---------------------------------------------------------------- usage / limits
def pacific_day():
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=8)).date().isoformat()


def usage():
    u = load("usage.json", {})
    if u.get("day") != pacific_day():  # resets at midnight Pacific
        u = {"day": pacific_day(), "count": {}, "recent": {}, "blocked_until": u.get("blocked_until", {})}
    u.setdefault("count", {}); u.setdefault("recent", {}); u.setdefault("blocked_until", {})
    return u


def model_ready(u, m, cfg):
    if u["blocked_until"].get(m, 0) > time.time():
        return False, "waiting for Google's limit to end"
    if u["count"].get(m, 0) >= cfg["daily_limit"]:
        return False, f"used {cfg['daily_limit']} of {cfg['daily_limit']} today"
    return True, ""


def pace(u, m, cfg):
    """Stay under the per-minute limit."""
    now = time.time()
    rec = [t for t in u["recent"].get(m, []) if now - t < 60]
    if len(rec) >= cfg["per_minute"]:
        wait = 61 - (now - min(rec))
        log(f"  waiting {wait:.0f}s ({cfg['per_minute']} requests per minute limit)")
        time.sleep(max(wait, 1))
    u["recent"][m] = [t for t in rec if time.time() - t < 60]


def record(u, m):
    u["count"][m] = u["count"].get(m, 0) + 1
    u["recent"].setdefault(m, []).append(time.time())
    save("usage.json", u)


# ---------------------------------------------------------------- synthesis
def find_audio(data):
    found = None
    for step in data.get("steps") or []:
        if step.get("type") == "model_output":
            for c in step.get("content") or []:
                if c.get("type") == "audio" and c.get("data"):
                    found = c
    if not found:
        for c in data.get("outputs") or []:  # older response shape
            if c.get("type") == "audio" and c.get("data"):
                found = c
    return found


def synth(text, voice, style, model):
    """One request -> WAV bytes."""
    if model.startswith("gemini-2.5"):  # older model: classic generateContent endpoint
        prefix = f"Say {style}: " if style else ""
        body = {"contents": [{"parts": [{"text": prefix + text}]}],
                "generationConfig": {"responseModalities": ["AUDIO"],
                                     "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
        d = call("POST", f"/models/{model}:generateContent", body)
        try:
            part = d["candidates"][0]["content"]["parts"][0]["inlineData"]
        except (KeyError, IndexError):
            raise ApiError(200, "no audio in answer: " + json.dumps(d)[:300])
        raw = base64.b64decode(part["data"])
        m = re.search(r"rate=(\d+)", part.get("mimeType", ""))
        return raw if raw[:4] == b"RIFF" else pcm_to_wav(raw, int(m.group(1)) if m else RATE)

    new = model.startswith("gemini-3.8")
    item = {"type": "text", "text": text if (new or not style) else f"Say {style}: {text}"}
    if style and new:
        item["annotations"] = [{"type": "speech_metadata", "style": style}]
    body = {"model": model,
            "input": [{"type": "user_input", "content": [item]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": voice}]}}
    d = call("POST", "/interactions", body)
    audio = find_audio(d)
    if not audio:
        raise ApiError(200, "no audio in answer: " + json.dumps(d)[:300])
    raw = base64.b64decode(audio["data"])
    return raw if raw[:4] == b"RIFF" else pcm_to_wav(raw)


def generate(text, voice, style, only_model=None):
    """Try the models in order. Returns (wav, model)."""
    cfg = config()
    u = usage()
    models = [only_model] if only_model else cfg["models"]
    notes = []
    for m in models:
        ok, why = model_ready(u, m, cfg)
        if not ok:
            notes.append(f"{m}: {why}")
            continue
        v = voice
        if v.startswith("voice_") and not m.startswith("gemini-3.8"):
            v = cfg["fallback_voice"]  # own voices only work on the 3.8 models
        tries = 0
        while True:
            pace(u, m, cfg)
            try:
                wav = synth(text, v, style, m)
                record(u, m)
                log(f"Model used: {m} ({u['count'][m]} of {cfg['daily_limit']} used today)"
                    + (f"; voice {v} (your own voice needs a 3.8 model)" if v != voice else ""))
                return wav, m
            except ApiError as e:
                if e.status == 429:
                    s = retry_seconds(e.text)
                    if s is not None and s < 60 and tries < 2:
                        tries += 1
                        log(f"  {m}: busy, waiting {s:.0f}s")
                        time.sleep(s + 1)
                        continue
                    u["blocked_until"][m] = time.time() + (s if s is not None else 900)
                    save("usage.json", u)
                    notes.append(f"{m}: Google says wait {('%.0f min' % (s / 60)) if s else 'a while'}")
                    break
                if e.status in (500, 502, 503, 504) and tries < 2:
                    tries += 1
                    time.sleep(5 * tries)
                    continue
                if e.status in (404, 500, 502, 503, 504):
                    notes.append(f"{m}: not available right now")
                    break
                if e.status in (400, 401, 403) and re.search(r"API key|API_KEY|PERMISSION|credential", e.text, re.I):
                    sys.exit("The API key is missing or not valid. Create one at "
                             "https://aistudio.google.com/apikey and save it in key.txt (or the environment).")
                raise
    sys.exit("No model could make the voice right now:\n  " + "\n  ".join(notes) +
             "\nThe daily limits reset at midnight Pacific time.")


def split_text(text, max_words=MAX_WORDS):
    if len(text.split()) <= max_words:
        return [text]
    units = []
    for para in re.split(r"\n\s*\n", text.strip()):
        if len(para.split()) <= max_words:
            units.append(para)
        else:
            units += re.findall(r"[^.!?]+[.!?]*\s*", para)
    chunks, cur = [], []
    for un in units:
        if cur and sum(len(x.split()) for x in cur) + len(un.split()) > max_words:
            chunks.append("\n\n".join(cur)); cur = []
        cur.append(un.strip())
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks


# ---------------------------------------------------------------- commands
def cmd_say(a):
    if a.file:
        text = open(a.file, encoding="utf-8").read()
    elif a.text:
        text = a.text
    else:
        text = sys.stdin.read()
    text = text.strip()
    if not text:
        sys.exit("No text given. Use --text, --file or pipe text in.")
    cfg = config()
    voice = resolve_voice(a.voice or cfg["default_voice"])
    chunks = split_text(text, a.max_words)
    if len(chunks) > 1:
        log(f"Long script: {len(chunks)} requests (about {a.max_words} words each).")
    wavs = []
    for ch in chunks:
        w, _ = generate(ch, voice, a.style, a.model)
        wavs.append(w)
    wav = wav_join(wavs) if len(wavs) > 1 else wavs[0]
    out = a.out or f"voiceover_{datetime.datetime.now():%Y%m%d_%H%M%S}.wav"
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    wav_path = out if out.lower().endswith(".wav") else os.path.splitext(out)[0] + ".wav"
    with open(wav_path, "wb") as f:
        f.write(wav)
    final = wav_path
    if a.mp3 or out.lower().endswith(".mp3"):
        mp3 = os.path.splitext(wav_path)[0] + ".mp3"
        if to_mp3(wav_path, mp3):
            final = mp3
            if out.lower().endswith(".mp3"):
                os.remove(wav_path)
        else:
            log("ffmpeg not found: kept the WAV file.")
    log(f"Length: {wav_seconds(wav):.1f}s")
    print(final)


def resolve_voice(v):
    for item in load("voices.json", []):
        if v.lower() in (item.get("name", "").lower(), item.get("id", "").lower()):
            return item["id"]
    return v


def cmd_voices(a):
    params = []
    for lang in a.lang or []:
        params.append(("language_code", lang))
    if a.gender:
        params.append(("gender", a.gender))
    if a.type:
        params.append(("type", a.type))
    if a.search:
        params.append(("search", a.search))
    params.append(("page_size", str(min(a.max, 1000))))
    shown, token = 0, None
    while shown < a.max:
        q = params + ([("page_token", token)] if token else [])
        d = call("GET", "/voices?" + urllib.parse.urlencode(q))
        for v in d.get("voices") or []:
            if a.json:
                print(json.dumps(v)); shown += 1; continue
            name = v.get("display_name") or v.get("displayName") or ""
            print(f"{v.get('id','')}\t{name}\t{v.get('gender','')}\t"
                  f"{v.get('language_code') or v.get('languageCode') or ''}\t{v.get('type','')}")
            shown += 1
            if shown >= a.max:
                break
        token = d.get("next_page_token") or d.get("nextPageToken")
        if not token:
            break


def cmd_design(a):
    body = {"store": True, "voice": {"model": "gemini-3.8-flash-tts", "type": "prompted",
                                      "display_name": a.name, "gender": a.gender,
                                      "language_code": a.lang, "prompted": {"input": a.desc}}}
    d = call("POST", "/voices", body)
    vid = d.get("id")
    if not vid:
        sys.exit("No voice id in answer: " + json.dumps(d)[:300])
    os.makedirs(os.path.join(DIR, "previews"), exist_ok=True)
    prev = None
    sa = d.get("sample_audio") or d.get("sampleAudio")
    if sa and sa.get("data"):
        wav = base64.b64decode(sa["data"])
        wav = wav if wav[:4] == b"RIFF" else pcm_to_wav(wav)
        prev = os.path.join(DIR, "previews", re.sub(r"\W+", "_", a.name) + ".wav")
        with open(prev, "wb") as f:
            f.write(wav_trim(wav, a.trim) if a.trim else wav)
    voices = [v for v in load("voices.json", []) if v.get("id") != vid]
    voices.append({"name": a.name, "id": vid, "description": a.desc, "preview": prev})
    save("voices.json", voices)
    log(f"Created voice {a.name}")
    print(vid)


def cmd_delete(a):
    voices = load("voices.json", [])
    vid = resolve_voice(a.voice)
    try:
        call("DELETE", "/voices/" + vid)
    except ApiError as e:
        if e.status != 404:
            raise
    save("voices.json", [v for v in voices if v.get("id") != vid])
    log("Deleted", a.voice)


def cmd_default(a):
    c = load("config.json", {})
    c["default_voice"] = resolve_voice(a.voice)
    if a.fallback:
        c["fallback_voice"] = a.fallback
    save("config.json", c)
    log("Default voice is now", c["default_voice"])


def cmd_usage(a):
    u, cfg = usage(), config()
    print(f"Day (Pacific): {u['day']}  | limit {cfg['daily_limit']} per model, {cfg['per_minute']} per minute")
    for m in cfg["models"]:
        ok, why = model_ready(u, m, cfg)
        print(f"  {m}: {u['count'].get(m, 0)} used" + ("" if ok else f"  ({why})"))


def cmd_board(a):
    items = json.load(open(a.items, encoding="utf-8"))
    cards = []
    for it in items:
        src = it["audio"]
        mp3 = os.path.splitext(src)[0] + ".mp3"
        mime, path = "audio/wav", src
        if to_mp3(src, mp3):
            mime, path = "audio/mpeg", mp3
        b64 = base64.b64encode(open(path, "rb").read()).decode()
        n = html.escape(it["name"])
        cards.append(f"""<section class="card">
  <h2>{n}</h2><p class="kind">{html.escape(it.get('kind', ''))}</p>
  <p>{html.escape(it.get('description', ''))}</p>
  <audio controls preload="metadata" src="data:{mime};base64,{b64}"></audio>
  <button data-name="{n}">Pick</button> <span class="msg"></span>
</section>""")
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pick a voice</title>
<style>
:root{{--bg:#fafaf8;--fg:#1d1d1b;--card:#fff;--line:#dcdad2;--accent:#2f6fed}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161616;--fg:#eee;--card:#202020;--line:#383838;--accent:#7aa5ff}}}}
body{{margin:0;padding:24px 16px;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,sans-serif}}
main{{max-width:640px;margin:0 auto}} h1{{font-size:1.4rem}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin:14px 0}}
.card h2{{margin:0;font-size:1.1rem}} .kind{{margin:0;color:#888;font-size:.85rem}}
audio{{width:100%;margin:8px 0}}
button{{background:var(--accent);color:#fff;border:0;border-radius:8px;padding:8px 18px;font-size:1rem;cursor:pointer}}
.msg{{margin-left:8px;font-size:.9rem}}
</style></head><body><main>
<h1>Pick a voice</h1><p>Listen, then press <b>Pick</b> on your favourite and tell me its name.</p>
{''.join(cards)}
</main><script>
document.querySelectorAll('button').forEach(b=>b.onclick=()=>{{
  const n=b.dataset.name, m=b.nextElementSibling;
  m.textContent='Tell Claude: '+n;
  try{{navigator.clipboard.writeText(n)}}catch(e){{}}
}});
</script></body></html>"""
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(page)
    print(a.out)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("say", help="make a voiceover")
    s.add_argument("--text"); s.add_argument("--file")
    s.add_argument("--voice", help="studio name (Kore), library id or your own voice name")
    s.add_argument("--style", help="a few words, e.g. 'tired' or 'warm and slow'")
    s.add_argument("--out", help="output path (.wav or .mp3)")
    s.add_argument("--mp3", action="store_true", help="also convert to mp3 (needs ffmpeg)")
    s.add_argument("--model", help="force one model (skips the fallback order)")
    s.add_argument("--max-words", type=int, default=MAX_WORDS)
    s.set_defaults(fn=cmd_say)

    s = sub.add_parser("voices", help="list library voices")
    s.add_argument("--search"); s.add_argument("--lang", action="append", help="e.g. en-US (repeatable)")
    s.add_argument("--gender"); s.add_argument("--type", choices=["prebuilt", "prompted", "replicated"])
    s.add_argument("--max", type=int, default=50); s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_voices)

    s = sub.add_parser("design", help="create your own voice from a description")
    s.add_argument("--name", required=True); s.add_argument("--desc", required=True)
    s.add_argument("--gender", default="male", choices=["male", "female", "neutral"])
    s.add_argument("--lang", default="en-US"); s.add_argument("--trim", type=float, default=0,
                                                              help="cut the saved preview to N seconds")
    s.set_defaults(fn=cmd_design)

    s = sub.add_parser("delete", help="delete one of your voices")
    s.add_argument("voice"); s.set_defaults(fn=cmd_delete)

    s = sub.add_parser("default", help="set the default voice")
    s.add_argument("voice"); s.add_argument("--fallback", help="studio voice used when an old model is needed")
    s.set_defaults(fn=cmd_default)

    s = sub.add_parser("usage", help="show today's counts"); s.set_defaults(fn=cmd_usage)

    s = sub.add_parser("board", help="build voices.html from a list of samples")
    s.add_argument("--items", default=os.path.join(DIR, "board.json"))
    s.add_argument("--out", default=os.path.join(DIR, "voices.html"))
    s.set_defaults(fn=cmd_board)

    a = p.parse_args()
    try:
        a.fn(a)
    except ApiError as e:
        sys.exit(f"Google answered with an error: {e}")


if __name__ == "__main__":
    main()
