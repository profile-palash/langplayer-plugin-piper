# Read aloud voice (Piper) — LangPlayer add-on

Hear words and sentences in a natural voice, on your own computer.
Nothing is sent to a server: the voice is made on your computer with
[Piper](https://github.com/rhasspy/piper), and it works offline once
the voice for a language has been downloaded.

## Languages

| Language | Voice | Download |
|---|---|---|
| English (`en`) | en_US-ljspeech-medium | about 61 MB |
| Spanish (`es`) | es_ES-davefx-medium | about 60 MB |
| German (`de`) | de_DE-thorsten-medium | about 60 MB |
| French (`fr`) | fr_FR-siwis-medium | about 60 MB |
| Bangla (`bn`) | bn_BD-google-medium | about 73 MB |
| Urdu (`ur`) | ur_PK-fasih-medium | about 61 MB |

The Piper program itself is another 18–25 MB depending on your
computer (Windows, macOS Intel/Apple silicon, Linux x86_64/arm64).

Only the voice you choose is downloaded: setting the add-on up
downloads Piper only — no voice, not even English. In LangPlayer
Settings → Installed plugins, download only the language you need
(size shown) and remove it any time. Speaking never downloads. Downloads come only from the official
Piper release on GitHub and the official `rhasspy/piper-voices`
collection on Hugging Face, over HTTPS, and every file is checked
against a pinned SHA-256 before it is used. Downloaded files live in
LangPlayer's app data (`plugin-data/piper`), so updating the add-on
does not download them again.

Hindi, Japanese, Chinese and Arabic voices exist for Piper but are
not included: their licences are non-commercial, unclear or unknown.
See `voices.json` (`excludedLanguages`) and `THIRD-PARTY-NOTICES.md`.

## How LangPlayer talks to it

One JSON request on stdin, one JSON reply on stdout, then the plugin
exits — nothing stays running and no memory is used while you watch.

```json
{"action": "setup"}
{"action": "download", "lang": "es"}
{"action": "remove", "lang": "es"}
{"action": "speak", "text": "Hello world", "lang": "en"}
{"action": "speak", "text": "Hola", "lang": "es", "speed": 0.8}
{"action": "status"}
```

`speak` plays the sound itself (`paplay`/`pw-play`/`aplay` on Linux,
`afplay` on macOS, PowerShell `SoundPlayer` on Windows). With
`"play": false` or `"outputPath": "<path>"` it keeps the WAV file and
returns its path instead. Errors come back as
`{"error": "message", "message": "<plain-language text>"}`.

## Development

```sh
python3 -m unittest test_plugin -v   # mock downloads, no network
python3 make_release.py              # release zip + latest.json
```

Piper is pinned to release `2023.11.14-2` and the voices to a fixed
`rhasspy/piper-voices` revision in `voices.json`. Do not move one pin
without the other: voices retrained after 2026-11-09 need Piper 1.5+
and do not load in the pinned binary. Two compatibility notes, both
handled in `main.py`/`voices.json`: the Bangla voice lists a few
two-codepoint diphthong sounds the pinned Piper cannot load, so the
plugin writes an adapted copy of its config without those entries
(the diphthong is spoken as its two single sounds); and Urdu is
pinned to v1 of its voice, because v2 needs a newer ONNX Runtime
than the pinned Piper carries.

Licences for Piper, espeak-ng, ONNX Runtime and each voice are in
`THIRD-PARTY-NOTICES.md`. This plugin's own code is MIT (`LICENSE`).

## Add-on contract

`plugin.json` declares this add-on's category, capabilities,
languages/hosts, sign-in needs, setup and settings schema version 2
for LangPlayer's pluggable add-on core. The older fields stay, so
LangPlayer 0.1.16 keeps working with it.
