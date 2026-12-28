# Third-party notices

This plugin bundles none of the software below. Piper and the voice
models are downloaded by the user, on their own computer, from the
official locations named here, and keep their own licences.

## Piper

- Piper 2023.11.14-2 — https://github.com/rhasspy/piper — MIT licence,
  copyright (c) 2022 Michael Hansen.
- piper-phonemize (in the same release archive) —
  https://github.com/rhasspy/piper-phonemize — MIT licence.
- espeak-ng (in the same release archive, used by Piper to turn text
  into sounds) — https://github.com/espeak-ng/espeak-ng —
  **GPL-3.0**. The plugin only runs the separate Piper program; it
  does not link to espeak-ng. If Piper's archive is ever redistributed
  (for example bundled into an installer), the GPL-3.0 terms for
  espeak-ng apply to that redistribution and its source must be
  offered.
- ONNX Runtime (in the same release archive) —
  https://github.com/microsoft/onnxruntime — MIT licence.

Note: Piper's actively developed successor (OHF-Voice/piper1-gpl) is
GPL-3.0. This plugin deliberately pins the older MIT-licensed
rhasspy/piper release.

## Voices (rhasspy/piper-voices)

Downloaded from https://huggingface.co/rhasspy/piper-voices at the
pinned revision in `voices.json`. Each voice's licence is the licence
of its training dataset, as stated in its model card:

| Voice | Licence | Source |
|---|---|---|
| en_US-ljspeech-medium | Public domain | LJ Speech dataset, https://keithito.com/LJ-Speech-Dataset/ |
| es_ES-davefx-medium | CC0 | OHF-Voice voice-datasets, https://github.com/OHF-Voice/voice-datasets |
| de_DE-thorsten-medium | CC0 | Thorsten-Voice, https://github.com/thorstenMueller/Thorsten-Voice |
| fr_FR-siwis-medium | CC BY 4.0 | SIWIS French Speech Synthesis Database, University of Edinburgh, https://datashare.is.ed.ac.uk/handle/10283/2353 |
| bn_BD-google-medium | CC BY-SA 4.0 and CMU licence | OpenSLR 37, http://www.openslr.org/37/ and festvox cmu_indic, http://festvox.org/cmu_indic/index.html |
| ur_PK-fasih-medium | MIT | https://huggingface.co/IhorShevchuk/piper-voice-ur-fasih |

Attribution for the CC BY / CC BY-SA voices is given in the table
above and in `voices.json`; keep it with any redistribution.

One open question to be aware of: the Spanish, German and French
voices were fine-tuned from the en_US "lessac" voice, whose own
training corpus (Blizzard 2013) was licensed for research use. The
model cards record only the licence of the dataset each voice was
directly trained on, and whether model weights inherit the base
corpus terms is unsettled. LangPlayer is free, and the voices are
downloaded by the user rather than redistributed, but this should be
re-checked before any commercial use. The English, Bangla and Urdu
voices do not have this issue (trained from scratch / from
LibriTTS-R / MIT).

Voices deliberately not included: Hindi (hi_IN-pratham, CC BY-NC-SA
4.0 — non-commercial), Japanese (CC BY-NC-SA 4.0 and needs Piper
1.7+), Chinese (zh_CN-huayan, licence unknown), Arabic
(ar_JO-kareem, licence unclear).
