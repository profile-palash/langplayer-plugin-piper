#!/usr/bin/env python3
"""LangPlayer voice plugin: natural read-aloud voice with Piper.

Protocol (apiVersion 1), one JSON request on stdin, one JSON reply on stdout:

  {"action": "setup"}
      Download Piper only (official rhasspy/piper GitHub release, pinned
      version + SHA-256 in voices.json). No voice is downloaded unless
      the user explicitly asks: {"action": "setup", "languages": ["es"]}
      downloads only those voices. Reply: {"ok": true,
      "piperVersion": str, "languages": [language status objects],
      "installed": [codes], "downloaded": [...]}
  {"action": "status"}
      Reply: {"ok": true, "piperVersion": str or null,
      "languages": [{"code","name","sizeBytes","downloaded"}...],
      "installed": [downloaded codes]}
  {"action": "download", "lang": "es"} / {"action": "remove", "lang": "es"}
      Download or remove only that language's voice; reply like status.
  {"action": "speak", "text": "...", "lang": "en"}
      Speak only if that voice was already downloaded; never downloads.
      Missing voice is a plain error telling the user where to download.
      Optional: "speed" (0.5-2.0, default 1.0), "speaker" (int),
      "play": false or "outputPath": "<path>" to keep the WAV file
      instead of playing it. Reply: {"ok": true, "lang": str,
      "voice": str, "played": bool, "wavPath": str or null}
  Errors: {"error": "message", "message": "<user-facing text>"}

Nothing is bundled with the plugin and nothing runs in the background:
Piper and each voice (about 60-77 MB) are downloaded once, over HTTPS
only from the official Piper release / rhasspy/piper-voices, verified
against the pinned SHA-256 in voices.json, and stored outside the
replaceable plugin directory in per-user app data
(plugin-data/piper, or $LANGPLAYER_PIPER_PLUGIN_DATA).
"""

import errno
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from contextlib import contextmanager
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ID = "piper"
USER_AGENT = "LangPlayer-Piper-Plugin"
MAX_TEXT_CHARS = 5000
LOCK_STALE_SECONDS = 15 * 60
LOCK_WAIT_SECONDS = 10 * 60

SETUP_MESSAGE = (
    "Could not set up the natural voice. "
    "Check your internet connection and try again."
)
SPEAK_MESSAGE = "Could not read that aloud. Please try again."


class PluginError(Exception):
    """An error whose message is safe to show to the user."""

    def __init__(self, message, wav_path=None):
        super().__init__(message)
        self.wav_path = wav_path


def load_config(path=None):
    with open(path or os.path.join(ROOT, "voices.json"), encoding="utf-8") as fh:
        return json.load(fh)


def plugin_data_dir():
    override = os.environ.get("LANGPLAYER_PIPER_PLUGIN_DATA", "").strip()
    if override:
        return os.path.abspath(override)
    return os.path.normpath(
        os.path.join(ROOT, "..", "..", "plugin-data", PLUGIN_ID)
    )


def platform_key(system=None, machine=None):
    """Map a platform tuple to a voices.json piper asset key, or None."""
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    machine = {
        "amd64": "x86_64",
        "x64": "x86_64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }.get(machine, machine)
    system = {"darwin": "macos", "windows": "windows", "linux": "linux"}.get(system)
    if system is None or machine not in ("x86_64", "arm64"):
        return None
    if system == "windows" and machine != "x86_64":
        return None  # the pinned Piper release has no Windows arm64 build
    return "%s-%s" % (system, machine)


def normalize_lang(lang):
    """'en_US' / 'en-US' / 'EN' -> 'en'; anything unusable -> ''."""
    if not isinstance(lang, str):
        return ""
    return re.split(r"[-_]", lang.strip().lower())[0]


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_url(url, config):
    """Only the two official HTTPS download locations are allowed."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.query or parsed.fragment:
        raise ValueError("downloads must use official HTTPS URLs")
    piper_prefix = "/rhasspy/piper/releases/download/%s/" % config["piper"]["version"]
    revisions = {config["voicesRevision"]}
    revisions.update(
        voice["revision"]
        for voice in config.get("voices", {}).values()
        if voice.get("revision")
    )
    voices_prefixes = [
        "/rhasspy/piper-voices/resolve/%s/" % revision for revision in revisions
    ]
    if parsed.netloc == "github.com" and parsed.path.startswith(piper_prefix):
        rest = parsed.path[len(piper_prefix):]
    elif parsed.netloc == "huggingface.co" and any(
        parsed.path.startswith(prefix) for prefix in voices_prefixes
    ):
        prefix = next(p for p in voices_prefixes if parsed.path.startswith(p))
        rest = parsed.path[len(prefix):]
    else:
        raise ValueError("downloads must use official HTTPS URLs")
    if not rest or ".." in rest.split("/"):
        raise ValueError("downloads must use official HTTPS URLs")


def download(url, destination, size, sha256, config, opener=None):
    """Download to destination, verifying the pinned size and SHA-256.

    The file only appears at destination once it is complete and verified;
    a failed or mismatched download leaves nothing behind.
    """
    _check_url(url, config)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    partial = destination + ".part.%d" % os.getpid()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    open_url = opener or (lambda req: urllib.request.urlopen(req, timeout=60))
    try:
        with open_url(request) as response, open(partial, "wb") as fh:
            written = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if size and written > size:
                    raise PluginError(SETUP_MESSAGE)
                fh.write(chunk)
        if size and os.path.getsize(partial) != size:
            raise PluginError(SETUP_MESSAGE)
        if sha256 and _sha256(partial).lower() != sha256.lower():
            raise PluginError(SETUP_MESSAGE)
        os.replace(partial, destination)
    except BaseException as exc:
        try:
            os.remove(partial)
        except OSError:
            pass
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            raise PluginError(
                "There is not enough space on this computer for the voice."
            )
        raise
    return destination


@contextmanager
def _install_lock(data_dir):
    """Serialise downloads so two speaks cannot fetch the same file twice."""
    os.makedirs(data_dir, exist_ok=True)
    lock_path = os.path.join(data_dir, ".install.lock")
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    fd = None
    while fd is None:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                stale = time.time() - os.path.getmtime(lock_path) > LOCK_STALE_SECONDS
            except OSError:
                stale = False
            if stale:
                try:
                    os.remove(lock_path)
                    continue
                except OSError:
                    pass
            if time.monotonic() > deadline:
                raise PluginError(SETUP_MESSAGE)
            time.sleep(0.25)
    try:
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        os.close(fd)
        try:
            os.remove(lock_path)
        except OSError:
            pass


def _safe_join(base, name):
    target = os.path.normpath(os.path.join(base, name))
    if target != base and not target.startswith(base + os.sep):
        raise PluginError(SETUP_MESSAGE)
    return target


def _extract_archive(archive_path, destination):
    """Extract a Piper .tar.gz/.zip, refusing paths that escape destination."""
    os.makedirs(destination, exist_ok=True)
    base = os.path.abspath(destination)
    if archive_path.endswith(".zip"):
        with zipfile.ZipFile(archive_path) as zf:
            for info in zf.infolist():
                target = _safe_join(base, info.filename)
                if info.is_dir():
                    os.makedirs(target, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    os.chmod(target, mode)
    else:
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                target = _safe_join(base, member.name)
                if member.isdir():
                    os.makedirs(target, exist_ok=True)
                elif member.issym() or member.islnk():
                    # Piper ships relative library symlinks (libx.so -> libx.so.1);
                    # only keep links that stay inside the install directory.
                    link_target = os.path.normpath(
                        os.path.join(os.path.dirname(target), member.linkname)
                    )
                    if os.path.isabs(member.linkname) or not (
                        link_target == base or link_target.startswith(base + os.sep)
                    ):
                        raise PluginError(SETUP_MESSAGE)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    if os.path.lexists(target):
                        os.remove(target)
                    if member.issym():
                        os.symlink(member.linkname, target)
                    else:
                        os.link(_safe_join(base, member.linkname), target)
                elif member.isfile():
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    src = tf.extractfile(member)
                    if src is None:
                        raise PluginError(SETUP_MESSAGE)
                    with src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(target, member.mode & 0o777 or 0o644)
                # device/fifo/etc members are ignored


def piper_dir(config, data_dir):
    return os.path.join(data_dir, "piper-" + config["piper"]["version"])


def piper_executable(config, data_dir, system=None):
    name = "piper.exe" if (system or platform.system()).lower() == "windows" else "piper"
    return os.path.join(piper_dir(config, data_dir), "piper", name)


def _piper_installed(config, data_dir):
    exe = piper_executable(config, data_dir)
    marker = os.path.join(piper_dir(config, data_dir), ".installed.json")
    if not (os.path.isfile(exe) and os.path.isfile(marker)):
        return False
    try:
        with open(marker, encoding="utf-8") as fh:
            return json.load(fh).get("version") == config["piper"]["version"]
    except (OSError, ValueError):
        return False


def ensure_piper(config, data_dir, downloader=None, key=None):
    """Download and unpack Piper if needed. Returns True if it downloaded."""
    if _piper_installed(config, data_dir):
        return False
    key = key or platform_key()
    asset = (config["piper"]["assets"] or {}).get(key or "")
    if not asset:
        raise PluginError("The natural voice is not available on this computer yet.")
    url = "https://github.com/rhasspy/piper/releases/download/%s/%s" % (
        config["piper"]["version"],
        asset["file"],
    )
    staging = piper_dir(config, data_dir) + ".staging.%d" % os.getpid()
    archive = os.path.join(data_dir, asset["file"] + ".download")
    try:
        (downloader or download)(
            url, archive, asset.get("size"), asset.get("sha256"), config
        )
        shutil.rmtree(staging, ignore_errors=True)
        _extract_archive(archive, staging)
        exe_name = "piper.exe" if key.startswith("windows") else "piper"
        exe = os.path.join(staging, "piper", exe_name)
        if not os.path.isfile(exe):
            raise PluginError(SETUP_MESSAGE)
        if not key.startswith("windows"):
            os.chmod(exe, 0o755)
        with open(os.path.join(staging, ".installed.json"), "w", encoding="utf-8") as fh:
            json.dump(
                {"version": config["piper"]["version"], "asset": asset["file"]}, fh
            )
        shutil.rmtree(piper_dir(config, data_dir), ignore_errors=True)
        os.replace(staging, piper_dir(config, data_dir))
    except PluginError:
        raise
    except Exception:
        raise PluginError(SETUP_MESSAGE)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        try:
            os.remove(archive)
        except OSError:
            pass
    return True


def voice_paths(config, data_dir, lang):
    voice = config["voices"][lang]
    model = os.path.join(data_dir, "voices", voice["name"] + ".onnx")
    return model, model + ".json"


def _voice_installed(config, data_dir, lang):
    voice = config["voices"][lang]
    model, model_config = voice_paths(config, data_dir, lang)
    return (
        os.path.isfile(model)
        and os.path.getsize(model) == voice["size"]
        and os.path.isfile(model_config)
        and os.path.getsize(model_config) == voice["configSize"]
    )


def ensure_voice(config, data_dir, lang, downloader=None):
    """Download one language's voice if needed. Returns True if downloaded."""
    if lang not in config["voices"]:
        raise PluginError("The natural voice does not support that language yet.")
    if _voice_installed(config, data_dir, lang):
        return False
    voice = config["voices"][lang]
    model, model_config = voice_paths(config, data_dir, lang)
    base = "https://huggingface.co/rhasspy/piper-voices/resolve/%s/" % (
        voice.get("revision") or config["voicesRevision"]
    )
    fetch = downloader or download
    try:
        fetch(
            base + voice["path"] + ".json",
            model_config,
            voice.get("configSize"),
            voice.get("configSha256"),
            config,
        )
        fetch(
            base + voice["path"],
            model,
            voice.get("size"),
            voice.get("sha256"),
            config,
        )
    except PluginError:
        raise
    except Exception:
        raise PluginError(SETUP_MESSAGE)
    return True


def installed_languages(config, data_dir):
    return [lang for lang in config["voices"] if _voice_installed(config, data_dir, lang)]


def _requested_languages(config, request, default):
    raw = request.get("languages")
    if raw is None and request.get("lang"):
        raw = [request["lang"]]
    if raw is None:
        return list(default)
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise PluginError(SETUP_MESSAGE)
    langs = []
    for item in raw:
        lang = normalize_lang(item)
        if lang == "all":
            return list(config["voices"])
        if lang not in config["voices"]:
            raise PluginError("The natural voice does not support that language yet.")
        if lang not in langs:
            langs.append(lang)
    return langs or list(default)


def language_status(config, data_dir):
    return [
        {
            "code": lang,
            "name": voice.get("label") or lang,
            "sizeBytes": int(voice.get("size") or 0) + int(voice.get("configSize") or 0),
            "downloaded": _voice_installed(config, data_dir, lang),
        }
        for lang, voice in config["voices"].items()
    ]


def _status_payload(config, data_dir, downloaded=None):
    payload = {
        "ok": True,
        "piperVersion": config["piper"]["version"]
        if _piper_installed(config, data_dir)
        else None,
        "languages": language_status(config, data_dir),
        "installed": installed_languages(config, data_dir),
    }
    if downloaded is not None:
        payload["downloaded"] = downloaded
    return payload


def do_setup(config, data_dir, request, downloader=None):
    # Engine only by default (#161): no English voice unless the user
    # explicitly chose languages. Explicit list kept for compatibility.
    if request.get("languages") is None and not request.get("lang"):
        langs = []
    else:
        langs = _requested_languages(config, request, [])
    downloaded = []
    with _install_lock(data_dir):
        if ensure_piper(config, data_dir, downloader):
            downloaded.append("piper")
        for lang in langs:
            if ensure_voice(config, data_dir, lang, downloader):
                downloaded.append(lang)
    return _status_payload(config, data_dir, downloaded)


def do_status(config, data_dir):
    return _status_payload(config, data_dir)


def _one_lang(config, request):
    lang = normalize_lang(request.get("lang") or "")
    if lang not in config["voices"]:
        raise PluginError("The natural voice does not support that language yet.")
    return lang


def do_download(config, data_dir, request, downloader=None):
    lang = _one_lang(config, request)
    downloaded = []
    with _install_lock(data_dir):
        if ensure_piper(config, data_dir, downloader):
            downloaded.append("piper")
        if ensure_voice(config, data_dir, lang, downloader):
            downloaded.append(lang)
    return _status_payload(config, data_dir, downloaded)


def do_remove(config, data_dir, request):
    lang = _one_lang(config, request)
    model, model_config = voice_paths(config, data_dir, lang)
    with _install_lock(data_dir):
        for path in (model, model_config, model_config + ".adapted.json"):
            try:
                os.remove(path)
            except OSError:
                pass
    return _status_payload(config, data_dir, [])


def player_command(wav_path, system=None, which=None):
    """Command that plays a WAV file on this platform, or None."""
    override = os.environ.get("LANGPLAYER_PIPER_PLAYER", "").strip()
    if override:
        return [override, wav_path]
    system = (system or platform.system()).lower()
    which = which or shutil.which
    if system == "darwin":
        return ["afplay", wav_path] if which("afplay") else None
    if system == "windows":
        escaped = wav_path.replace("'", "''")
        return [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "(New-Object Media.SoundPlayer '%s').PlaySync()" % escaped,
        ]
    for player in ("paplay", "pw-play", "aplay"):
        if which(player):
            return [player, wav_path]
    return None


def adapted_config_path(config, data_dir, lang):
    """Voice config the pinned Piper can load.

    Voices trained with Piper 1.5+ (Bangla, Urdu) list a few
    two-codepoint diphthong phonemes ("aɪ", ...) in their phoneme map,
    which the pinned 2023 Piper refuses to load. Dropping just those
    entries makes Piper speak the diphthong as its two single sounds
    instead. The downloaded, checksum-verified config is left
    untouched; the adapted copy sits beside it.
    """
    _, model_config = voice_paths(config, data_dir, lang)
    try:
        with open(model_config, encoding="utf-8") as fh:
            voice_config = json.load(fh)
    except (OSError, ValueError):
        return model_config
    phoneme_map = voice_config.get("phoneme_id_map") or {}
    if not any(len(key) > 1 for key in phoneme_map):
        return model_config
    voice_config["phoneme_id_map"] = {
        key: value for key, value in phoneme_map.items() if len(key) == 1
    }
    for key in ("hop_length", "piper_version"):
        voice_config.pop(key, None)
    adapted = model_config + ".adapted.json"
    content = json.dumps(voice_config, ensure_ascii=False, sort_keys=True)
    try:
        with open(adapted, encoding="utf-8") as fh:
            if fh.read() == content:
                return adapted
    except OSError:
        pass
    temporary = adapted + ".tmp.%d" % os.getpid()
    with open(temporary, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(temporary, adapted)
    return adapted


def synthesize(config, data_dir, lang, text, wav_path, speed=1.0, speaker=None,
               runner=None):
    model, _ = voice_paths(config, data_dir, lang)
    exe = piper_executable(config, data_dir)
    command = [
        exe,
        "--model", model,
        "--config", adapted_config_path(config, data_dir, lang),
        "--output_file", wav_path,
        "--espeak_data", os.path.join(os.path.dirname(exe), "espeak-ng-data"),
        "--length_scale", "%.3f" % (1.0 / speed),
        "--quiet",
    ]
    if speaker is not None:
        command += ["--speaker", str(speaker)]
    run = runner or subprocess.run
    try:
        result = run(
            command,
            input=text.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
    except Exception:
        raise PluginError(SPEAK_MESSAGE)
    if result.returncode != 0 or not (
        os.path.isfile(wav_path) and os.path.getsize(wav_path) > 44
    ):
        raise PluginError(SPEAK_MESSAGE)


def do_speak(config, data_dir, request, downloader=None, runner=None):
    text = request.get("text")
    if not isinstance(text, str) or not text.strip():
        raise PluginError("There is no text to read aloud.")
    text = " ".join(text.split())
    if len(text) > MAX_TEXT_CHARS:
        raise PluginError("That text is too long to read aloud.")
    lang = normalize_lang(request.get("lang") or config["defaultLanguage"])
    if lang not in config["voices"]:
        raise PluginError("The natural voice does not support that language yet.")
    try:
        speed = float(request.get("speed") or 1.0)
    except (TypeError, ValueError):
        speed = 1.0
    speed = min(2.0, max(0.5, speed))
    speaker = request.get("speaker")
    if speaker is not None:
        try:
            speaker = int(speaker)
        except (TypeError, ValueError):
            speaker = None

    # Never download on speak (#161): user downloads a language first
    # in Settings -> Installed plugins.
    if not _voice_installed(config, data_dir, lang):
        label = config["voices"][lang].get("label") or lang
        raise PluginError(
            "Piper voice for %s is not downloaded yet. "
            "Download it in Settings \u2192 Installed plugins." % label
        )
    if not _piper_installed(config, data_dir):
        raise PluginError(
            "Piper is not set up yet. Open Settings \u2192 Installed plugins "
            "and download a voice first."
        )

    output_path = request.get("outputPath")
    keep = bool(output_path) or request.get("play") is False or request.get("returnWav")
    if output_path:
        wav_path = os.path.abspath(str(output_path))
        os.makedirs(os.path.dirname(wav_path) or ".", exist_ok=True)
    else:
        fd, wav_path = tempfile.mkstemp(prefix="langplayer-voice-", suffix=".wav")
        os.close(fd)
    try:
        synthesize(config, data_dir, lang, text, wav_path, speed, speaker, runner)
        if keep:
            return {
                "ok": True,
                "lang": lang,
                "voice": config["voices"][lang]["name"],
                "played": False,
                "wavPath": wav_path,
            }
        command = player_command(wav_path)
        if not command:
            keep = True  # hand the WAV back instead of deleting it
            raise PluginError(
                "The voice was made, but no sound player was found on this computer.",
                wav_path=wav_path,
            )
        run = runner or subprocess.run
        try:
            result = run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         timeout=300)
        except Exception:
            raise PluginError(SPEAK_MESSAGE)
        if result.returncode != 0:
            raise PluginError(SPEAK_MESSAGE)
        return {
            "ok": True,
            "lang": lang,
            "voice": config["voices"][lang]["name"],
            "played": True,
            "wavPath": None,
        }
    finally:
        if not keep:
            try:
                os.remove(wav_path)
            except OSError:
                pass


def handle(request, config=None, data_dir=None, downloader=None, runner=None):
    config = config or load_config()
    data_dir = data_dir or plugin_data_dir()
    if not isinstance(request, dict):
        raise PluginError("Invalid request.")
    action = request.get("action")
    if action == "setup":
        return do_setup(config, data_dir, request, downloader)
    if action == "speak":
        return do_speak(config, data_dir, request, downloader, runner)
    if action == "status":
        return do_status(config, data_dir)
    if action == "download":
        return do_download(config, data_dir, request, downloader)
    if action == "remove":
        return do_remove(config, data_dir, request)
    raise PluginError("Unsupported action.")


def main():
    try:
        request = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        request = None
    try:
        payload = handle(request)
    except PluginError as exc:
        payload = {"error": "message", "message": str(exc)}
        if exc.wav_path:
            payload["wavPath"] = exc.wav_path
    except Exception:
        payload = {"error": "message", "message": SPEAK_MESSAGE}
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
