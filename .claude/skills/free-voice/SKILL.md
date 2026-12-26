---
name: free-voice
description: Make free, high-quality AI voiceovers, narration and text-to-speech audio with Google Gemini TTS. Use whenever the user asks for a voice, voiceover, narration, read-aloud, spoken script, TTS audio, to "pick a voice", or to design/change the voice. Uses only Python's standard library.
---

# free-voice: free Gemini voiceovers

`voice.py` (in this folder) turns a script into a WAV/MP3 with Google's Gemini TTS free tier. No pip installs. Run it with `python3 <this folder>/voice.py ...` (this folder is `~/.claude/skills/free-voice/`, or `.claude/skills/free-voice/` in the repo).

## Make a voiceover (the normal case)

```bash
python3 ~/.claude/skills/free-voice/voice.py say --file script.txt --out projects/my-video/voiceover.wav
python3 ~/.claude/skills/free-voice/voice.py say --text "Hello there." --style "warm and slow" --voice Charon --mp3
```

- Default voice = `default_voice` in `config.json` (the user's pick). `--voice` overrides it: a studio name (Kore, Puck, Charon, Leda, Sulafat, Algenib, Achird, Gacrux, ...), a library id, or the name of one of the user's own voices (`voices.json`).
- The path printed on stdout is the finished file. The "Model used" line on stderr: tell the user in one line which model was used.
- Pass `--out` into the project folder (e.g. `projects/<name>/voiceover.wav`). Add `--mp3` for an mp3 copy (needs ffmpeg).

## Rules that save the free quota

- **The WHOLE script is ONE request.** Never call `say` once per sentence. Join the full script into one file/text. `voice.py` splits automatically only when it is over ~1,500 words (~10 min of audio).
- Free tier: **10 requests per day per model, 3 per minute.** `voice.py` tries these in order and skips full ones: `gemini-3.8-flash-tts`, `gemini-3.8-flash-lite-tts`, `gemini-3.1-flash-tts-preview`, `gemini-2.5-flash-preview-tts`. Counts live in `usage.json` (reset at midnight Pacific); Google's answer always wins (HTTP 429 wait times are handled automatically). Check with `voice.py usage`.
- The limit is per Google project, not per key.
- Own voices (`voice_...` ids) only work on the two 3.8 models; on older models the `fallback_voice` from `config.json` is used.

## Writing the script for the voice

- Write numbers as words ("twenty twenty-six", "three hundred dollars").
- Keep the text verbatim: what is written is what is spoken. Put the delivery in `--style` (a few words, e.g. "tired", "excited, fast").
- Inline tags go right into the text in **angle brackets**: `<sigh>` `<laugh>` `<chuckle>` `<breath>` `<whispers>` `<short pause>` `<long pause>`. Don't use sound-effect tags (applause, thuds).
- Match the user's editing style from the workspace CLAUDE.md (fast, punchy) when writing narration.

## Voices

- 30 studio voices, e.g. Kore (firm), Puck (upbeat), Charon (informative), Leda (youthful), Sulafat (warm), Algenib (gravelly), Achird (friendly), Gacrux (mature).
- 200+ more: `voice.py voices --search warm --lang en-US --max 30` (lists `id`, name, gender, language).
- Own voice from a description (free, not counted in the 10/day):
  `voice.py design --name Maya --desc "28, bright alto, light American accent, fast and cheerful" --gender female --lang en-US --trim 12`
  It prints the `voice_...` id and stores name + id in `voices.json`. Remove one with `voice.py delete NAME`.
- Set the default: `voice.py default NAME --fallback Puck`.

## "Pick a voice" flow (also at the end of setup)

1. Ask the user in one line what they want (e.g. "deep calm narrator").
2. Design 3 own voices from 3 different fitting descriptions (`design --trim 12`).
3. Make 2 studio-voice samples with `say --model gemini-2.5-flash-preview-tts` (keeps the good models free), then cut them to ~12 s.
4. Write `board.json` (list of `{name, kind, description, audio}`), run `voice.py board`, and show `voices.html` (players + a "Pick" button that copies the name). Wait for the answer.
5. `voice.py default NAME`, then `voice.py delete` the own voices that were not picked.

## Setup / the key

The key lives in `key.txt` in this folder (never committed, never print or log it). Create a free one at https://aistudio.google.com/apikey. Environment variable `GEMINI_API_KEY` also works. If calls fail with "key is missing or not valid", ask the user to paste a fresh key into `key.txt`.

## Privacy

Google's free tier may use the text to improve its products: don't send anything private.
