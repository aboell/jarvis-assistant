# Adding a language

Every language Jarvis listens and speaks in is one file, `src/jarvis/languages/<code>.py`, with the same
shape. Nothing else in the code names a language: speech recognition, the AI's instructions, the voice,
the yes/no/stop words and the speech clean-up all read the languages listed in `config.toml`.

## 1. Copy the template

Copy `src/jarvis/languages/es.py` to `<code>.py`, where `<code>` is Whisper's two-letter code
(`fr`, `de`, `it`, `pt`, ...). Then fill in:

| Field | What it is |
|---|---|
| `code`, `name`, `native` | `"fr"`, `"French"` (for the AI's instructions), `"français"` (said at warm-up) |
| `voices` | A voice per engine that can speak it, the preferred engine first: `{"kokoro": "ff_siwis"}`. Kokoro's voice names start with their language (`e` Spanish, `f` French, `i` Italian, `p` Portuguese, `h` Hindi, `j` Japanese, `z` Mandarin). Phonon's 31M model and Piper's voices are English only. |
| `yes`, `no` | Words that answer a confirmation ("Delete it? Yes or no?"). Leave out words that are common in other senses (Spanish leaves out "para", which also means "for"): a yes containing a no word counts as a no. |
| `exit` | How a request starts that ends the session ("goodbye"). |
| `hush` | A whole request meaning "stop talking" ("stop", "never mind"); regex alternatives. |
| `phrases` | Jarvis's own fixed lines, translated. Every key in `ENGLISH_PHRASES` (`languages/__init__.py`); a missing one is said in English. |
| `digits` | zero..nine, for phone numbers read digit by digit. |
| `degrees` | How to say °F, °C and a bare °. |
| `clean` | Optional: a function for this language's own speech fixes (English uses it for "ETA"). |
| `hallucinations` | What Whisper "hears" in silence in this language ("gracias"), treated as nothing said. |

## 2. List it in config.toml

```toml
[voice]
languages = ["en", "fr"]                 # the main one first
language_voices = { fr = "ff_siwis" }    # optional: overrides the module's voice
```

With more than one language, Whisper must be a multilingual model: an `.en` model (`base.en`) is
switched to its twin (`base`) automatically. `small` hears other languages noticeably better than `base`,
but is slower on the CPU.

## 3. Translate the screen

The HUD's on-screen text is in `src/jarvis/languages/ui/<code>.json`, read when Jarvis starts. Copy
`es.json` and translate the right-hand side:

- `text`: each piece of English on the screen, exactly as the page shows it, and its translation.
- `templates`: text with parts that change, `{}` for each part (`"{} MIN AGO": "HACE {} MIN"`). Use
  `{1}`, `{2}` in the translation to put the parts in another order, or to leave one out (English plurals
  are a `{}` holding "s" or nothing; reword where the language's plural differs).

Missing text stays in English, so a partial file works. To list what isn't translated yet:

```
.venv\Scripts\python.exe scripts\ui_text.py <code>
```

(It reads the page and its scripts, so it also lists some code-looking strings; skip those, and brand
names.) The screen is in the Language switch's language (AUDIO on CORE), or the main language on AUTO;
`static/i18n.js` translates it as it's drawn. What people wrote (replies, texts, device and file names)
is left as it is.

## 4. Test it

`tests/test_languages.py` checks every module listed in its `parametrize` for completeness (all phrases,
ten digits, the word lists compile). Add the new code there, and run the tests; `tests/test_ui_text.py`
checks every ui file.

## How a request flows

1. Whisper detects the language among the listed ones (`stt.pick_language`). Another language than the
   main one needs some confidence; short or mumbled requests stay in the main language.
2. The AI is told which language the request was in (`; spoken in Spanish` after the time in the
   message) and replies in it.
3. The reply is cleaned up with that language's rules and spoken with its voice.
4. Announcements (reminders, email, alerts), typed requests and confirmation questions stay in the main
   language.
