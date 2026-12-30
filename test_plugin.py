#!/usr/bin/env python3
"""Unit tests for the Piper read-aloud add-on. No network, no real Piper:
downloads and subprocess runs are faked with small local fixtures."""

import copy
import hashlib
import io
import json
import os
import re
import tarfile
import tempfile
import unittest
import zipfile
from unittest import mock

import main as plugin

HEX64 = re.compile(r"^[0-9a-f]{64}$")


def small_config():
    """Real voices.json shape, but tiny sizes so fixtures can 'install'."""
    config = copy.deepcopy(plugin.load_config())
    for voice in config["voices"].values():
        voice["size"] = 4
        voice["configSize"] = 2
    return config


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


class FakeDownloader:
    """Writes the exact bytes ensure_* expects, and records every URL."""

    def __init__(self, config):
        self.config = config
        self.urls = []

    def __call__(self, url, destination, size, sha256, config):
        self.urls.append(url)
        if url.endswith((".tar.gz", ".zip")):
            # A minimal Piper archive: piper/piper (or piper.exe).
            exe = "piper.exe" if url.endswith(".zip") else "piper"
            buffer = io.BytesIO()
            if url.endswith(".zip"):
                with zipfile.ZipFile(buffer, "w") as zf:
                    zf.writestr("piper/" + exe, b"fake piper")
            else:
                with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
                    data = b"fake piper"
                    info = tarfile.TarInfo("piper/" + exe)
                    info.size = len(data)
                    info.mode = 0o755
                    tf.addfile(info, io.BytesIO(data))
            write(destination, buffer.getvalue())
        elif url.endswith(".onnx.json"):
            write(destination, b"{}")
        else:
            write(destination, b"onnx")
        return destination


class PlatformAndLangTest(unittest.TestCase):
    def test_platform_key(self):
        self.assertEqual(plugin.platform_key("Linux", "x86_64"), "linux-x86_64")
        self.assertEqual(plugin.platform_key("Linux", "aarch64"), "linux-arm64")
        self.assertEqual(plugin.platform_key("Darwin", "arm64"), "macos-arm64")
        self.assertEqual(plugin.platform_key("Windows", "AMD64"), "windows-x86_64")
        # The pinned Piper release has no Windows arm64 build.
        self.assertIsNone(plugin.platform_key("Windows", "arm64"))
        self.assertIsNone(plugin.platform_key("FreeBSD", "x86_64"))

    def test_normalize_lang(self):
        self.assertEqual(plugin.normalize_lang("en_US"), "en")
        self.assertEqual(plugin.normalize_lang("EN-us"), "en")
        self.assertEqual(plugin.normalize_lang(" bn "), "bn")
        self.assertEqual(plugin.normalize_lang(None), "")
        self.assertEqual(plugin.normalize_lang(3), "")


class UrlAndDownloadTest(unittest.TestCase):
    def setUp(self):
        self.config = plugin.load_config()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_official_pinned_urls_allowed(self):
        version = self.config["piper"]["version"]
        plugin._check_url(
            "https://github.com/rhasspy/piper/releases/download/%s/piper_linux_x86_64.tar.gz" % version,
            self.config)
        revision = self.config["voicesRevision"]
        plugin._check_url(
            "https://huggingface.co/rhasspy/piper-voices/resolve/%s/en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx" % revision,
            self.config)

    def test_unofficial_or_mutable_urls_rejected(self):
        bad = [
            "http://github.com/rhasspy/piper/releases/download/x/y.tar.gz",
            "https://example.com/rhasspy/piper/releases/download/x/y.tar.gz",
            # Mutable branch instead of the pinned voices revision.
            "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/x.onnx",
            "https://huggingface.co/rhasspy/piper-voices/resolve/%s/../secret" % self.config["voicesRevision"],
            "https://github.com/rhasspy/piper/releases/download/%s/x.tar.gz?dl=1" % self.config["piper"]["version"],
        ]
        for url in bad:
            with self.assertRaises(ValueError, msg=url):
                plugin._check_url(url, self.config)

    def fake_opener(self, body):
        def opener(request):
            response = mock.MagicMock()
            response.read.side_effect = [body, b""]
            response.__enter__ = mock.Mock(return_value=response)
            response.__exit__ = mock.Mock(return_value=False)
            return response
        return opener

    def test_download_verifies_size_and_hash(self):
        body = b"voice-bytes"
        url = ("https://huggingface.co/rhasspy/piper-voices/resolve/%s/x.onnx"
               % self.config["voicesRevision"])
        destination = os.path.join(self.tmp.name, "x.onnx")
        plugin.download(url, destination, len(body),
                        hashlib.sha256(body).hexdigest(), self.config,
                        opener=self.fake_opener(body))
        with open(destination, "rb") as fh:
            self.assertEqual(fh.read(), body)

    def test_download_mismatch_leaves_nothing_behind(self):
        body = b"voice-bytes"
        url = ("https://huggingface.co/rhasspy/piper-voices/resolve/%s/x.onnx"
               % self.config["voicesRevision"])
        destination = os.path.join(self.tmp.name, "x.onnx")
        with self.assertRaises(plugin.PluginError):
            plugin.download(url, destination, len(body), "0" * 64,
                            self.config, opener=self.fake_opener(body))
        self.assertFalse(os.path.exists(destination))
        self.assertEqual(os.listdir(self.tmp.name), [])


class SetupAndStatusTest(unittest.TestCase):
    def setUp(self):
        self.config = small_config()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = self.tmp.name

    def test_status_before_setup(self):
        status = plugin.do_status(self.config, self.data_dir)
        self.assertIsNone(status["piperVersion"])
        self.assertEqual(status["installed"], [])
        self.assertEqual({x["code"] for x in status["languages"]}, set(self.config["voices"]))
        self.assertTrue(all(x["sizeBytes"] == 6 and not x["downloaded"] for x in status["languages"]))

    def test_setup_downloads_engine_only_no_english(self):
        downloader = FakeDownloader(self.config)
        # Force a known platform asset regardless of the test machine.
        with mock.patch.object(plugin, "platform_key", return_value="linux-x86_64"):
            result = plugin.do_setup(self.config, self.data_dir, {}, downloader)
            self.assertEqual(result["downloaded"], ["piper"])
            self.assertEqual(result["installed"], [])
            self.assertFalse(any(u.endswith(".onnx") for u in downloader.urls))
            again = plugin.do_setup(self.config, self.data_dir, {}, downloader)
            self.assertEqual(again["downloaded"], [])
        self.assertTrue(all(u.startswith("https://") for u in downloader.urls))

    def test_setup_requested_languages(self):
        downloader = FakeDownloader(self.config)
        with mock.patch.object(plugin, "platform_key", return_value="linux-x86_64"):
            result = plugin.do_setup(
                self.config, self.data_dir,
                {"languages": ["es_ES", "bn", "es"]}, downloader)
        self.assertEqual(result["installed"], ["es", "bn"])

    def test_unsupported_language_is_a_plain_error(self):
        with self.assertRaises(plugin.PluginError):
            plugin.do_setup(self.config, self.data_dir,
                            {"languages": ["hi"]}, FakeDownloader(self.config))


class SpeakTest(unittest.TestCase):
    def setUp(self):
        self.config = small_config()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = self.tmp.name
        downloader = FakeDownloader(self.config)
        with mock.patch.object(plugin, "platform_key", return_value="linux-x86_64"):
            plugin.do_setup(self.config, self.data_dir, {}, downloader)
            plugin.do_download(self.config, self.data_dir, {"lang": "en"}, downloader)

    def fake_runner(self, command, **kwargs):
        self.command = command
        self.stdin = kwargs.get("input")
        if "--output_file" in command:
            write(command[command.index("--output_file") + 1], b"RIFF" + b"\0" * 100)
        return mock.Mock(returncode=0)

    def test_speak_keeps_wav_when_not_playing(self):
        output = os.path.join(self.data_dir, "out.wav")
        result = plugin.do_speak(
            self.config, self.data_dir,
            {"text": "  Hello   world ", "lang": "en_US",
             "outputPath": output, "speed": 99},
            runner=self.fake_runner)
        self.assertTrue(result["ok"])
        self.assertFalse(result["played"])
        self.assertEqual(result["wavPath"], output)
        self.assertEqual(self.stdin, b"Hello world")
        # Speed is clamped to 2.0, so length_scale is 0.500.
        self.assertIn("0.500", self.command)

    def test_speak_rejects_empty_and_unsupported(self):
        with self.assertRaises(plugin.PluginError):
            plugin.do_speak(self.config, self.data_dir, {"text": "  "},
                            runner=self.fake_runner)
        with self.assertRaises(plugin.PluginError):
            plugin.do_speak(self.config, self.data_dir,
                            {"text": "hi", "lang": "ja"},
                            runner=self.fake_runner)

    def test_adapted_config_drops_diphthongs(self):
        _, model_config = plugin.voice_paths(self.config, self.data_dir, "en")
        write(model_config, json.dumps({
            "phoneme_id_map": {"a": [1], "aɪ": [2]},
            "hop_length": 256, "piper_version": "1.5",
        }).encode())
        adapted = plugin.adapted_config_path(self.config, self.data_dir, "en")
        with open(adapted, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["phoneme_id_map"], {"a": [1]})
        self.assertNotIn("hop_length", data)


class OnDemandTest(unittest.TestCase):
    def setUp(self):
        self.config = small_config()
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.data_dir = self.tmp.name
        self.downloader = FakeDownloader(self.config)
        with mock.patch.object(plugin, "platform_key", return_value="linux-x86_64"):
            plugin.do_setup(self.config, self.data_dir, {}, self.downloader)
    def test_download_one_only_idempotent_remove(self):
        r = plugin.do_download(self.config, self.data_dir, {"lang":"es"}, self.downloader)
        self.assertEqual(r["installed"], ["es"])
        n=len(self.downloader.urls)
        r = plugin.do_download(self.config, self.data_dir, {"lang":"es"}, self.downloader)
        self.assertEqual(r["downloaded"], []); self.assertEqual(len(self.downloader.urls), n)
        plugin.do_download(self.config, self.data_dir, {"lang":"de"}, self.downloader)
        r = plugin.do_remove(self.config, self.data_dir, {"lang":"es"})
        self.assertEqual(r["installed"], ["de"])
    def test_speak_not_downloaded_downloads_nothing(self):
        n=len(self.downloader.urls)
        with self.assertRaises(plugin.PluginError) as cm:
            plugin.do_speak(self.config, self.data_dir, {"text":"Hola","lang":"es"}, downloader=self.downloader)
        self.assertIn("not downloaded yet", str(cm.exception))
        self.assertEqual(len(self.downloader.urls), n)

class PlayerCommandTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("LANGPLAYER_PIPER_PLAYER", None)

    def test_linux_player_order(self):
        which = lambda name: "/usr/bin/" + name if name == "aplay" else None
        self.assertEqual(
            plugin.player_command("/tmp/x.wav", system="Linux", which=which),
            ["aplay", "/tmp/x.wav"])
        self.assertIsNone(
            plugin.player_command("/tmp/x.wav", system="Linux",
                                  which=lambda name: None))

    def test_windows_path_is_escaped(self):
        command = plugin.player_command("C:\\it's.wav", system="Windows")
        self.assertIn("it''s.wav", command[-1])


class MetadataTest(unittest.TestCase):
    """voices.json / plugin.json / shipped files stay consistent."""

    def test_voices_are_pinned_and_licensed(self):
        config = plugin.load_config()
        self.assertRegex(config["voicesRevision"], r"^[0-9a-f]{40}$")
        for asset in config["piper"]["assets"].values():
            self.assertRegex(asset["sha256"], HEX64)
            self.assertGreater(asset["size"], 0)
        for lang, voice in config["voices"].items():
            self.assertRegex(voice["sha256"], HEX64, lang)
            self.assertRegex(voice["configSha256"], HEX64, lang)
            self.assertTrue(voice["licence"], lang)
            self.assertNotIn(lang, config["excludedLanguages"])

    def test_plugin_manifest_matches_voices(self):
        with open(os.path.join(plugin.ROOT, "plugin.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        config = plugin.load_config()
        self.assertEqual(manifest["id"], "piper")
        self.assertEqual(manifest["type"], "voice")
        self.assertEqual(set(manifest["languages"]), set(config["voices"]))

    def test_licence_files_present(self):
        for name in ("LICENSE", "THIRD-PARTY-NOTICES.md", "make_release.py"):
            self.assertTrue(os.path.isfile(os.path.join(plugin.ROOT, name)), name)

    def test_handle_rejects_unknown_action(self):
        with self.assertRaises(plugin.PluginError):
            plugin.handle({"action": "dance"}, config=small_config(),
                          data_dir=tempfile.mkdtemp())


if __name__ == "__main__":
    unittest.main()
