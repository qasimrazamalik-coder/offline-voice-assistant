import argparse
import json
import logging
import os
import queue
import re
import shutil
import string
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

import numpy as np

try:
    import pyautogui
except ImportError:
    pyautogui = None

try:
    import pyttsx3
except ImportError:
    pyttsx3 = None

try:
    import sounddevice as sd
except ImportError:
    sd = None

try:
    from vosk import KaldiRecognizer, Model
except ImportError:
    KaldiRecognizer = None
    Model = None

try:
    import whisper
except ImportError:
    whisper = None

try:
    from sentence_transformers import SentenceTransformer
except ImportError:
    SentenceTransformer = None

try:
    from sklearn.metrics.pairwise import cosine_similarity
except ImportError:
    cosine_similarity = None

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
except ImportError:
    TfidfVectorizer = None


APP_DIR = Path(__file__).resolve().parent
CACHE_DIR = APP_DIR / "cache"
LOG_FILE = CACHE_DIR / "assistant.log"


class Config:
    vosk_model_path = Path(
        os.environ.get(
            "VOSK_MODEL_EN",
            os.environ.get(
                "VOSK_MODEL_PATH",
                APP_DIR / "models" / "vosk-model-small-en-us-0.15",
            ),
        )
    )
    urdu_vosk_model_path = Path(
        os.environ.get("VOSK_MODEL_UR", APP_DIR / "models" / "vosk-model-small-ur-0.22")
    )
    stt_backend = os.environ.get("STT_BACKEND", "auto").lower()
    mic_device = os.environ.get("MIC_DEVICE")
    whisper_model_name = os.environ.get("WHISPER_MODEL", "tiny")
    whisper_cache_dir = Path(os.environ.get("WHISPER_CACHE_DIR", APP_DIR / "models" / "whisper"))
    allow_whisper_download = os.environ.get("ASSISTANT_ALLOW_WHISPER_DOWNLOAD", "0") == "1"
    nlp_model_path = os.environ.get("ASSISTANT_NLP_MODEL", APP_DIR / "models" / "all-MiniLM-L6-v2")
    allow_model_download = os.environ.get("ASSISTANT_ALLOW_MODEL_DOWNLOAD", "0") == "1"
    memory_file = Path(os.environ.get("ASSISTANT_MEMORY_FILE", APP_DIR / "memory.json"))
    screenshot_dir = Path(os.environ.get("SCREENSHOT_DIR", APP_DIR / "screenshots"))
    music_dir = Path(os.environ.get("MUSIC_DIR", Path.home() / "Music"))
    wake_words = [
        word.strip().lower()
        for word in os.environ.get("WAKE_WORDS", "jarvis,hey jarvis,computer,یاروس,جاروِس,کمپیوٹر").split(",")
        if word.strip()
    ]
    listen_seconds = float(os.environ.get("LISTEN_SECONDS", "3"))
    command_seconds = float(os.environ.get("COMMAND_SECONDS", "7"))
    sample_rate = int(os.environ.get("SAMPLE_RATE", "16000"))
    require_wake_word = os.environ.get("REQUIRE_WAKE_WORD", "0") == "1"
    file_search_roots = [
        Path(item)
        for item in os.environ.get(
            "FILE_SEARCH_ROOTS",
            f"{Path.home() / 'Desktop'};{Path.home() / 'Documents'};{Path.home() / 'Downloads'};{APP_DIR}",
        ).split(";")
        if item.strip()
    ]
    max_file_results = int(os.environ.get("MAX_FILE_RESULTS", "3000"))
    semantic_threshold = float(os.environ.get("SEMANTIC_THRESHOLD", "0.42"))
    confirm_threshold = float(os.environ.get("CONFIRM_THRESHOLD", "0.55"))
    tts_rate = int(os.environ.get("TTS_RATE", "175"))
    tts_volume = float(os.environ.get("TTS_VOLUME", "1.0"))


def setup_logging():
    CACHE_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        filename=LOG_FILE,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def normalize_text(text):
    text = text.lower().strip()
    punctuation = string.punctuation + "؟،۔"
    text = text.translate(str.maketrans("", "", punctuation))
    return re.sub(r"\s+", " ", text)


def mic_device_value():
    if Config.mic_device is None or Config.mic_device == "":
        return None
    text = str(Config.mic_device).strip()
    return int(text) if text.isdigit() else text


URDU_COMMANDS = {
    "open_chrome": ("chrome kholo", "browser kholo", "کروم کھولو", "براوزر کھولو"),
    "open_vscode": ("vs code kholo", "code kholo", "وی ایس کوڈ کھولو", "کوڈ کھولو"),
    "open_notepad": ("notepad kholo", "نوٹ پیڈ کھولو"),
    "open_calculator": ("calculator kholo", "کیلکولیٹر کھولو"),
    "open_explorer": ("files kholo", "folder kholo", "فائلیں کھولو", "فولڈر کھولو"),
    "play_music": ("music chalao", "gana chalao", "میوزک چلاؤ", "گانا چلاؤ"),
    "pause_media": ("music roko", "gana roko", "میوزک روکو", "گانا روکو"),
    "volume_up": ("awaz tez", "volume barhao", "آواز تیز", "والیوم بڑھاؤ"),
    "volume_down": ("awaz kam", "volume kam", "آواز کم", "والیوم کم"),
    "screenshot": ("screenshot lo", "screen capture karo", "سکرین شاٹ لو", "سکرین کی تصویر لو"),
    "shutdown": ("computer band karo", "shutdown karo", "کمپیوٹر بند کرو", "شٹ ڈاؤن کرو"),
    "time": ("time batao", "waqt batao", "وقت بتاؤ", "ٹائم بتاؤ"),
    "date": ("date batao", "tareekh batao", "تاریخ بتاؤ", "ڈیٹ بتاؤ"),
    "system_info": ("system batao", "computer status", "سسٹم بتاؤ", "کمپیوٹر کی حالت"),
    "repeat": ("dobara bolo", "phir bolo", "دوبارہ بولو", "پھر بولو"),
    "cancel": ("cancel", "rok do", "رک جاؤ", "منسوخ"),
}


class Memory:
    def __init__(self, path=Config.memory_file):
        self.path = Path(path)
        self.data = self.load()

    def load(self):
        if not self.path.exists():
            return {"version": 1, "graph": {}}

        try:
            with self.path.open("r", encoding="utf-8") as file:
                data = json.load(file)
        except json.JSONDecodeError:
            backup = self.path.with_suffix(".corrupt.json")
            self.path.replace(backup)
            logging.warning("Corrupt memory moved to %s", backup)
            return {"version": 1, "graph": {}}
        except OSError as exc:
            logging.warning("Could not read memory file: %s", exc)
            return {"version": 1, "graph": {}}

        if not isinstance(data, dict) or "graph" not in data:
            return {"version": 1, "graph": {}}

        data.setdefault("version", 1)
        return data

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix="memory-", suffix=".json", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(self.data, file, indent=2)
            Path(temp_name).replace(self.path)
        except OSError as exc:
            logging.error("Could not save memory: %s", exc)
            try:
                Path(temp_name).unlink(missing_ok=True)
            except OSError:
                pass

    def learn(self, command, intent):
        if not command or intent == "unknown":
            return

        command = normalize_text(command)
        graph = self.data.setdefault("graph", {})
        item = graph.setdefault(command, {"intents": {}, "last_intent": None, "last_seen": None})
        intents = item.setdefault("intents", {})
        intents[intent] = intents.get(intent, 0) + 1
        item["last_intent"] = intent
        item["last_seen"] = int(time.time())
        self.save()

    def recall(self, command):
        command = normalize_text(command)
        item = self.data.get("graph", {}).get(command)
        if not item:
            return None

        intents = item.get("intents", {})
        if not intents:
            return item.get("last_intent")

        return max(intents, key=intents.get)

    def forget(self, command):
        command = normalize_text(command)
        removed = self.data.get("graph", {}).pop(command, None)
        if removed is not None:
            self.save()
        return removed is not None


class WakeWord:
    def __init__(self, wake_words=None):
        self.wake_words = wake_words or Config.wake_words
        self.patterns = [
            re.compile(rf"(^|\s){re.escape(word)}($|\s)")
            for word in self.wake_words
        ]

    def detect(self, text):
        text = normalize_text(text)
        return any(pattern.search(text) for pattern in self.patterns)


class Voice:
    def __init__(self, model_path=Config.vosk_model_path, on_status=None):
        self.on_status = on_status or (lambda message: None)
        self.q = queue.Queue()

        missing = []
        if sd is None:
            missing.append("sounddevice")
        if Model is None or KaldiRecognizer is None:
            missing.append("vosk")
        if missing:
            raise RuntimeError(f"Missing audio dependencies: {', '.join(missing)}")

        self.model_path = Path(model_path)
        if not self.model_path.exists():
            raise FileNotFoundError(f"Vosk model not found: {self.model_path}")

        self.model = Model(str(self.model_path))

    def callback(self, indata, frames, callback_time, status):
        if status:
            logging.warning("Microphone status: %s", status)
        mono = np.asarray(indata)
        if mono.ndim > 1:
            mono = mono[:, 0]
        self.q.put(mono.astype(np.int16, copy=False).tobytes())

    def clear_queue(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def listen(self, timeout=5):
        self.clear_queue()
        recognizer = KaldiRecognizer(self.model, 16000)
        final_text = ""

        try:
            with sd.InputStream(
                samplerate=Config.sample_rate,
                blocksize=4000,
                dtype="int16",
                channels=1,
                device=mic_device_value(),
                callback=self.callback,
            ):
                start = time.time()
                while time.time() - start < timeout:
                    try:
                        data = self.q.get(timeout=0.5)
                    except queue.Empty:
                        continue

                    try:
                        accepted = recognizer.AcceptWaveform(data)
                    except Exception as exc:
                        logging.warning("Vosk rejected audio frame: %s", exc)
                        continue

                    if accepted:
                        text = json.loads(recognizer.Result()).get("text", "")
                        if text:
                            return normalize_text(text)

                    partial = json.loads(recognizer.PartialResult()).get("partial", "")
                    if partial:
                        final_text = normalize_text(partial)
        except Exception as exc:
            logging.exception("Listening failed")
            self.on_status(f"Microphone error: {exc}")
            return ""

        result = json.loads(recognizer.FinalResult()).get("text", "")
        return normalize_text(result or final_text)

    def record_wav(self, path, seconds=3):
        frames = []

        def collect(indata, frame_count, callback_time, status):
            if status:
                logging.warning("Diagnostic mic status: %s", status)
            mono = np.asarray(indata)
            if mono.ndim > 1:
                mono = mono[:, 0]
            frames.append(mono.astype(np.int16, copy=False).copy())

        with sd.InputStream(
            samplerate=Config.sample_rate,
            blocksize=4000,
            dtype="int16",
            channels=1,
            device=mic_device_value(),
            callback=collect,
        ):
            time.sleep(seconds)

        audio = np.concatenate(frames) if frames else np.array([], dtype=np.int16)
        with wave.open(str(path), "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(Config.sample_rate)
            file.writeframes(audio.tobytes())
        return path, int(audio.size)


class WhisperVoice:
    def __init__(self, on_status=None):
        self.on_status = on_status or (lambda message: None)
        if sd is None:
            raise RuntimeError("Missing audio dependency: sounddevice")
        if whisper is None:
            raise RuntimeError("Missing Urdu/multilingual dependency: openai-whisper")

        Config.whisper_cache_dir.mkdir(parents=True, exist_ok=True)
        expected_model = Config.whisper_cache_dir / f"{Config.whisper_model_name}.pt"
        if not expected_model.exists() and not Config.allow_whisper_download:
            raise FileNotFoundError(
                f"Whisper model not found: {expected_model}. "
                "Set ASSISTANT_ALLOW_WHISPER_DOWNLOAD=1 once to download it."
            )

        self.model = whisper.load_model(
            Config.whisper_model_name,
            download_root=str(Config.whisper_cache_dir),
        )

    def listen(self, timeout=5):
        try:
            samplerate = 16000
            self.on_status("Recording")
            audio = sd.rec(
                int(timeout * samplerate),
                samplerate=samplerate,
                channels=1,
                dtype="float32",
                device=mic_device_value(),
            )
            sd.wait()
            audio = audio.reshape(-1)
            result = self.model.transcribe(audio, fp16=False, language=None)
            return normalize_text(result.get("text", ""))
        except Exception as exc:
            logging.exception("Whisper listening failed")
            self.on_status(f"Whisper error: {exc}")
            return ""


class HybridVoice:
    def __init__(self, on_status=None):
        self.on_status = on_status or (lambda message: None)
        self.vosk = None
        self.whisper = None

        if Config.stt_backend in ("auto", "vosk"):
            try:
                self.vosk = Voice(on_status=on_status)
                self.on_status("English Vosk ready")
            except Exception as exc:
                logging.warning("Vosk unavailable: %s", exc)
                self.on_status(f"Vosk unavailable: {exc}")

        if Config.stt_backend in ("auto", "whisper"):
            try:
                self.whisper = WhisperVoice(on_status=on_status)
                self.on_status("Urdu/Multilingual Whisper ready")
            except Exception as exc:
                logging.warning("Whisper unavailable: %s", exc)
                self.on_status(f"Whisper unavailable: {exc}")

        if self.vosk is None and self.whisper is None:
            raise RuntimeError("No speech recognizer is available")

    def listen(self, timeout=5, prefer_urdu=False):
        if prefer_urdu and self.whisper is not None:
            return self.whisper.listen(timeout=timeout)

        if self.vosk is not None:
            text = self.vosk.listen(timeout=timeout)
            if text:
                return text

        if self.whisper is not None:
            return self.whisper.listen(timeout=timeout)

        return ""

    def record_wav(self, path, seconds=3):
        if self.vosk is None:
            raise RuntimeError("Vosk recorder is not available")
        return self.vosk.record_wav(path, seconds=seconds)


class TTSWorker:
    def __init__(self):
        self.queue = queue.Queue()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def speak(self, text, wait=True):
        done = threading.Event()
        self.queue.put((text, done))
        if wait:
            done.wait(timeout=20)

    def _run(self):
        engine = None
        if pyttsx3 is not None:
            try:
                engine = pyttsx3.init()
                engine.setProperty("rate", Config.tts_rate)
                engine.setProperty("volume", Config.tts_volume)
            except Exception as exc:
                logging.warning("pyttsx3 init failed: %s", exc)

        while True:
            text, done = self.queue.get()
            try:
                if engine is not None:
                    engine.say(text)
                    engine.runAndWait()
                else:
                    subprocess.run(
                        [
                            "powershell",
                            "-NoProfile",
                            "-Command",
                            (
                                "Add-Type -AssemblyName System.Speech; "
                                "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                                f"$s.Speak({json.dumps(text)});"
                            ),
                        ],
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
            except Exception as exc:
                logging.warning("TTS failed: %s", exc)
            finally:
                done.set()


class NLP:
    def __init__(self, threshold=Config.semantic_threshold):
        self.threshold = threshold
        self.semantic_ready = False
        self.ml_ready = False
        self.model = None
        self.keys = []
        self.vecs = []
        self.tfidf = None
        self.tfidf_matrix = None

        self.intent_examples = {
            "open_chrome": [
                "open chrome browser",
                "launch google chrome",
                "start internet browser",
                "open browser",
                "chrome kholo",
                "browser kholo",
                "کروم کھولو",
                "براوزر کھولو",
            ],
            "open_vscode": [
                "open visual studio code",
                "launch vscode",
                "start code editor",
                "open code",
                "code kholo",
                "وی ایس کوڈ کھولو",
                "کوڈ کھولو",
            ],
            "open_notepad": [
                "open notepad",
                "launch notepad",
                "start text editor",
                "notepad kholo",
                "نوٹ پیڈ کھولو",
            ],
            "open_calculator": [
                "open calculator",
                "launch calculator",
                "start calculator",
                "calculator kholo",
                "کیلکولیٹر کھولو",
            ],
            "open_explorer": [
                "open file explorer",
                "show files",
                "open documents folder",
                "files kholo",
                "folder kholo",
                "فائلیں کھولو",
                "فولڈر کھولو",
            ],
            "play_music": [
                "play music",
                "start music",
                "play a song",
                "start audio",
                "music chalao",
                "gana chalao",
                "میوزک چلاؤ",
                "گانا چلاؤ",
            ],
            "pause_media": [
                "pause music",
                "pause media",
                "stop music for now",
                "music roko",
                "میوزک روکو",
            ],
            "volume_up": [
                "volume up",
                "increase volume",
                "make it louder",
                "awaz tez",
                "volume barhao",
                "آواز تیز",
                "والیوم بڑھاؤ",
            ],
            "volume_down": [
                "volume down",
                "decrease volume",
                "make it quieter",
                "awaz kam",
                "volume kam",
                "آواز کم",
                "والیوم کم",
            ],
            "screenshot": [
                "take screenshot",
                "capture screen",
                "save screen image",
                "screenshot lo",
                "screen capture karo",
                "سکرین شاٹ لو",
            ],
            "shutdown": [
                "shutdown computer",
                "turn off pc",
                "power off computer",
                "computer band karo",
                "shutdown karo",
                "کمپیوٹر بند کرو",
            ],
            "time": [
                "what time is it",
                "tell me the time",
                "current time",
                "time batao",
                "waqt batao",
                "وقت بتاؤ",
            ],
            "date": [
                "what date is it",
                "today date",
                "current date",
                "date batao",
                "tareekh batao",
                "تاریخ بتاؤ",
            ],
            "system_info": [
                "system information",
                "computer status",
                "battery and ram",
                "system batao",
                "سسٹم بتاؤ",
            ],
            "mic_test": [
                "test microphone",
                "mic test",
                "check microphone",
                "microphone diagnostic",
                "مائیک چیک کرو",
            ],
            "open_file": [
                "open file",
                "open folder",
                "open document",
                "file kholo",
                "folder kholo",
                "document kholo",
                "فائل کھولو",
                "فولڈر کھولو",
            ],
            "close_window": [
                "close window",
                "close file",
                "band karo",
                "window band karo",
                "file band karo",
                "ونڈو بند کرو",
                "فائل بند کرو",
            ],
            "close_app": [
                "close chrome",
                "close vscode",
                "close notepad",
                "close calculator",
                "app band karo",
                "ایپ بند کرو",
            ],
            "repeat": [
                "repeat that",
                "say that again",
                "dobara bolo",
                "دوبارہ بولو",
            ],
            "cancel": [
                "cancel",
                "stop listening",
                "go back",
                "rok do",
                "رک جاؤ",
            ],
        }

        self.keyword_rules = {
            "open_chrome": ("chrome", "browser", "internet", "کروم", "براوزر"),
            "open_vscode": ("vscode", "visual studio", "code editor", "وی ایس کوڈ", "کوڈ کھولو"),
            "open_notepad": ("notepad", "نوٹ پیڈ"),
            "open_calculator": ("calculator", "کیلکولیٹر"),
            "open_explorer": ("file explorer", "files", "folder", "فائلیں", "فولڈر"),
            "play_music": ("play music", "song", "audio", "music chalao", "gana", "میوزک", "گانا"),
            "pause_media": ("pause music", "pause media", "music roko", "روکو"),
            "volume_up": ("volume up", "louder", "increase volume", "awaz tez", "آواز تیز"),
            "volume_down": ("volume down", "quieter", "decrease volume", "awaz kam", "آواز کم"),
            "screenshot": ("screenshot", "capture screen", "screen capture", "سکرین شاٹ"),
            "shutdown": ("shutdown", "turn off", "power off", "band karo", "بند کرو"),
            "time": ("time", "waqt", "وقت", "ٹائم"),
            "date": ("date", "today", "tareekh", "تاریخ"),
            "system_info": ("system info", "computer status", "battery", "ram", "سسٹم"),
            "mic_test": ("mic test", "test microphone", "check microphone", "microphone diagnostic", "مائیک"),
            "open_file": ("open file", "open folder", "open document", "file kholo", "folder kholo", "document kholo", "فائل", "فولڈر"),
            "close_window": ("close window", "close file", "window band", "file band", "band karo", "ونڈو بند", "فائل بند"),
            "close_app": ("close chrome", "close vscode", "close notepad", "close calculator", "app band", "ایپ بند"),
            "repeat": ("repeat", "again", "dobara", "دوبارہ"),
            "cancel": ("cancel", "stop", "go back", "rok do", "رک جاؤ"),
        }

        self.load_semantic_model()
        self.load_ml_model()

    def load_semantic_model(self):
        if SentenceTransformer is None or cosine_similarity is None:
            logging.warning("Semantic NLP unavailable; using keyword fallback")
            return

        model_path = Path(Config.nlp_model_path)
        if not model_path.exists() and not Config.allow_model_download:
            logging.info("DNN NLP model not found locally at %s; skipping download", model_path)
            return

        try:
            self.model = SentenceTransformer(str(Config.nlp_model_path))
            phrases = []
            keys = []
            for key, examples in self.intent_examples.items():
                for example in examples:
                    keys.append(key)
                    phrases.append(example)

            self.keys = keys
            self.vecs = self.model.encode(phrases)
            self.semantic_ready = True
        except Exception as exc:
            logging.warning("Could not load semantic NLP; using keyword fallback: %s", exc)

    def load_ml_model(self):
        if TfidfVectorizer is None or cosine_similarity is None:
            logging.warning("TF-IDF ML fallback unavailable; using keyword fallback")
            return

        phrases = []
        keys = []
        for key, examples in self.intent_examples.items():
            for example in examples:
                keys.append(key)
                phrases.append(example)

        self.tfidf = TfidfVectorizer(ngram_range=(1, 2), lowercase=True)
        self.tfidf_matrix = self.tfidf.fit_transform(phrases)
        self.tfidf_keys = keys
        self.ml_ready = True

    def predict(self, text):
        text = normalize_text(text)
        semantic_intent, semantic_score = self.semantic_predict(text)
        ml_intent, ml_score = self.ml_predict(text)
        keyword_intent, keyword_score = self.keyword_predict(text)

        if semantic_score >= self.threshold:
            return semantic_intent, float(semantic_score), "semantic"
        if ml_score >= 0.22:
            return ml_intent, float(ml_score), "tfidf-ml"
        if keyword_intent != "unknown":
            return keyword_intent, keyword_score, "keyword"
        return "unknown", 0.0, "none"

    def semantic_predict(self, text):
        if not self.semantic_ready:
            return "unknown", 0.0

        query = self.model.encode([text])
        scores = cosine_similarity(query, self.vecs)[0]
        best_index = int(scores.argmax())
        return self.keys[best_index], float(scores[best_index])

    def ml_predict(self, text):
        if not self.ml_ready:
            return "unknown", 0.0

        query = self.tfidf.transform([text])
        scores = cosine_similarity(query, self.tfidf_matrix)[0]
        best_index = int(scores.argmax())
        return self.tfidf_keys[best_index], float(scores[best_index])

    def keyword_predict(self, text):
        for intent, keywords in self.keyword_rules.items():
            if any(keyword in text for keyword in keywords):
                return intent, 0.5
        return "unknown", 0.0


class RPA:
    def __init__(self):
        self.app_paths = {
            "chrome": [
                shutil.which("chrome"),
                os.environ.get("CHROME_PATH"),
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                str(Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ],
            "vscode": [
                shutil.which("code"),
                os.environ.get("VSCODE_PATH"),
                str(Path.home() / "AppData" / "Local" / "Programs" / "Microsoft VS Code" / "Code.exe"),
                r"C:\Program Files\Microsoft VS Code\Code.exe",
            ],
        }

    def resolve_app(self, app):
        for candidate in self.app_paths.get(app, []):
            if candidate and Path(candidate).exists():
                return [candidate]
        return None

    def open_app(self, app):
        commands = {
            "chrome": self.resolve_app("chrome") or ["cmd", "/c", "start", "", "chrome"],
            "vscode": self.resolve_app("vscode") or ["cmd", "/c", "start", "", "code"],
            "notepad": ["notepad"],
            "calculator": ["calc"],
            "explorer": ["explorer"],
        }
        command = commands.get(app)
        if not command:
            return False, f"Unknown app: {app}"

        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Opening {app}"
        except OSError as exc:
            logging.exception("Could not open app")
            return False, str(exc)

    def close_app(self, app):
        process_names = {
            "chrome": "chrome.exe",
            "vscode": "Code.exe",
            "code": "Code.exe",
            "notepad": "notepad.exe",
            "calculator": "CalculatorApp.exe",
        }
        process = process_names.get(app)
        if not process:
            return False, f"I do not know how to close {app}"

        result = subprocess.run(
            ["taskkill", "/IM", process, "/T", "/F"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return True, f"Closed {app}"
        return False, f"{app} was not running"

    def close_window(self):
        if pyautogui is None:
            return False, "pyautogui is not installed"
        try:
            pyautogui.hotkey("alt", "f4")
            return True, "Closed the active window"
        except Exception as exc:
            logging.exception("Could not close active window")
            return False, str(exc)

    def open_path(self, path):
        try:
            os.startfile(str(path))
            return True, f"Opening {Path(path).name}"
        except OSError as exc:
            logging.exception("Could not open path")
            return False, str(exc)

    def find_path(self, query):
        query = normalize_text(query)
        if not query:
            return None

        direct = Path(query.strip('"'))
        if direct.exists():
            return direct

        best = None
        best_score = 0
        scanned = 0
        for root in Config.file_search_roots:
            root = Path(root)
            if not root.exists():
                continue
            try:
                iterator = root.rglob("*")
                for path in iterator:
                    scanned += 1
                    if scanned > Config.max_file_results:
                        break
                    name = normalize_text(path.stem + " " + path.name)
                    score = 0
                    if query in name:
                        score = len(query) / max(len(name), 1)
                    else:
                        words = [word for word in query.split() if len(word) > 1]
                        if words:
                            score = sum(1 for word in words if word in name) / len(words)
                    if score > best_score:
                        best = path
                        best_score = score
            except OSError as exc:
                logging.warning("Skipping file search root %s: %s", root, exc)
            if scanned > Config.max_file_results:
                break
        return best if best_score >= 0.45 else None

    def screenshot(self):
        if pyautogui is None:
            return False, "pyautogui is not installed"

        Config.screenshot_dir.mkdir(parents=True, exist_ok=True)
        path = Config.screenshot_dir / f"screenshot-{time.strftime('%Y%m%d-%H%M%S')}.png"
        try:
            pyautogui.screenshot().save(path)
            return True, f"Screenshot saved: {path.name}"
        except Exception as exc:
            logging.exception("Screenshot failed")
            return False, str(exc)

    def play_music(self):
        music_files = []
        if Config.music_dir.exists():
            for extension in ("*.mp3", "*.wav", "*.flac", "*.m4a"):
                music_files.extend(Config.music_dir.glob(extension))

        if not music_files:
            return False, f"No music files found in {Config.music_dir}"

        try:
            os.startfile(str(music_files[0]))
            return True, f"Playing {music_files[0].name}"
        except OSError as exc:
            logging.exception("Could not play music")
            return False, str(exc)

    def media_key(self, key):
        if pyautogui is None:
            return False, "pyautogui is not installed"
        try:
            pyautogui.press(key)
            return True, "Done"
        except Exception as exc:
            logging.exception("Media key failed")
            return False, str(exc)

    def system_info(self):
        details = []
        try:
            import psutil

            details.append(f"CPU {psutil.cpu_percent(interval=0.2):.0f} percent")
            details.append(f"RAM {psutil.virtual_memory().percent:.0f} percent")
            battery = psutil.sensors_battery()
            if battery:
                details.append(f"Battery {battery.percent:.0f} percent")
        except ImportError:
            details.append("Install psutil for CPU, RAM, and battery details")

        return True, ". ".join(details)

    def shutdown(self):
        try:
            subprocess.Popen(["shutdown", "/s", "/t", "5"])
            return True, "Shutdown scheduled in 5 seconds"
        except OSError as exc:
            logging.exception("Shutdown failed")
            return False, str(exc)


def list_input_devices():
    if sd is None:
        return []

    devices = []
    for index, device in enumerate(sd.query_devices()):
        if int(device.get("max_input_channels", 0)) > 0:
            devices.append((index, str(device.get("name", f"Input {index}"))))
    return devices


def selected_device_label():
    for index, name in list_input_devices():
        if str(index) == str(Config.mic_device):
            return f"{index}: {name}"
    devices = list_input_devices()
    return f"{devices[0][0]}: {devices[0][1]}" if devices else "No input devices"


def whisper_model_path():
    return Config.whisper_cache_dir / f"{Config.whisper_model_name}.pt"


def download_whisper_model(on_status):
    if whisper is None:
        on_status("openai-whisper is not installed")
        return False

    Config.whisper_cache_dir.mkdir(parents=True, exist_ok=True)
    model_file = whisper_model_path()
    if model_file.exists():
        on_status(f"Whisper model already exists: {model_file.name}")
        return True

    try:
        on_status("Downloading Whisper model. This can take a while.")
        whisper.load_model(Config.whisper_model_name, download_root=str(Config.whisper_cache_dir))
        on_status(f"Whisper model ready: {model_file.name}")
        return True
    except Exception as exc:
        logging.exception("Whisper model download failed")
        if model_file.exists():
            try:
                model_file.unlink()
                on_status("Removed incomplete Whisper model file")
            except OSError:
                pass
        on_status(f"Whisper download failed: {exc}")
        return False


class Dashboard:
    def __init__(self):
        self.assistant = None
        self.root = tk.Tk()
        self.root.title("JARVIS Offline Control")
        self.root.geometry("900x680")
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self.status_var = tk.StringVar(value="Idle")
        self.command_var = tk.StringVar()
        self.intent_var = tk.StringVar(value="Intent: -")
        self.confidence_var = tk.StringVar(value="Confidence: -")
        self.model_var = tk.StringVar(value="Models: checking")
        self.mic_var = tk.StringVar(value=selected_device_label())
        self.level_var = tk.DoubleVar(value=0)
        self.meter_stream = None

        self.build()

    def attach(self, assistant):
        self.assistant = assistant

    def build(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(3, weight=1)

        top = ttk.Frame(self.root, padding=10)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(6, weight=1)

        ttk.Button(top, text="Start", command=self.start).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(top, text="Stop", command=self.stop).grid(row=0, column=1, sticky="w")
        ttk.Button(top, text="Push To Talk", command=self.push_to_talk).grid(row=0, column=2, padx=(8, 8))
        ttk.Button(top, text="Test Speak", command=self.test_speak).grid(row=0, column=3, padx=(0, 8))
        ttk.Button(top, text="Test Listen", command=self.test_listen).grid(row=0, column=4, padx=(0, 8))
        ttk.Button(top, text="Setup Check", command=self.setup_check).grid(row=0, column=5, padx=(0, 8))
        ttk.Label(top, textvariable=self.status_var).grid(row=0, column=6, sticky="e")

        devices = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        devices.grid(row=1, column=0, sticky="ew")
        devices.columnconfigure(1, weight=1)

        ttk.Label(devices, text="Mic").grid(row=0, column=0, sticky="w", padx=(0, 8))
        labels = [f"{index}: {name}" for index, name in list_input_devices()]
        self.mic_combo = ttk.Combobox(devices, textvariable=self.mic_var, values=labels, state="readonly")
        self.mic_combo.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.mic_combo.bind("<<ComboboxSelected>>", lambda event: self.set_mic_device())
        ttk.Button(devices, text="Apply Mic", command=self.set_mic_device).grid(row=0, column=2, padx=(0, 8))
        ttk.Button(devices, text="Mic Meter", command=self.toggle_meter).grid(row=0, column=3, padx=(0, 8))
        ttk.Progressbar(devices, variable=self.level_var, maximum=100).grid(row=0, column=4, sticky="ew")
        devices.columnconfigure(4, weight=1)

        info = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        info.grid(row=2, column=0, sticky="ew")
        info.columnconfigure(2, weight=1)
        ttk.Label(info, textvariable=self.intent_var).grid(row=0, column=0, sticky="w", padx=(0, 16))
        ttk.Label(info, textvariable=self.confidence_var).grid(row=0, column=1, sticky="w", padx=(0, 16))
        ttk.Label(info, textvariable=self.model_var).grid(row=0, column=2, sticky="e")

        self.log = tk.Text(self.root, height=18, wrap="word")
        self.log.grid(row=3, column=0, sticky="nsew", padx=10, pady=(0, 10))

        commands = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        commands.grid(row=4, column=0, sticky="ew")
        for i in range(8):
            commands.columnconfigure(i, weight=1)
        buttons = [
            ("Chrome", "open chrome"),
            ("VS Code", "open visual studio code"),
            ("Notepad", "open notepad"),
            ("Calculator", "open calculator"),
            ("Open File", "open file"),
            ("Close Window", "close window"),
            ("Screenshot", "take screenshot"),
            ("Time", "what time is it"),
        ]
        for column, (label, command) in enumerate(buttons):
            ttk.Button(commands, text=label, command=lambda cmd=command: self.run_command(cmd)).grid(
                row=0, column=column, sticky="ew", padx=(0 if column == 0 else 4, 0)
            )

        models = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        models.grid(row=5, column=0, sticky="ew")
        models.columnconfigure(2, weight=1)
        ttk.Button(models, text="Refresh Models", command=self.refresh_model_status).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(models, text="Download Urdu Model", command=self.download_urdu_model).grid(row=0, column=1, padx=(0, 8))
        ttk.Label(models, text="Whisper tiny enables local Urdu/multilingual speech").grid(row=0, column=2, sticky="w")

        bottom = ttk.Frame(self.root, padding=(10, 0, 10, 10))
        bottom.grid(row=6, column=0, sticky="ew")
        bottom.columnconfigure(0, weight=1)

        entry = ttk.Entry(bottom, textvariable=self.command_var)
        entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        entry.bind("<Return>", lambda event: self.send_command())

        ttk.Button(bottom, text="Send", command=self.send_command).grid(row=0, column=1, padx=(0, 8))
        ttk.Button(bottom, text="Clear", command=lambda: self.log.delete("1.0", "end")).grid(row=0, column=2)
        self.refresh_model_status()

    def start(self):
        if self.assistant:
            self.assistant.start()

    def stop(self):
        if self.assistant:
            self.assistant.stop()

    def send_command(self):
        command = self.command_var.get().strip()
        if not command or not self.assistant:
            return
        self.command_var.set("")
        self.run_command(command)

    def run_command(self, command):
        if not self.assistant:
            return
        threading.Thread(
            target=self.assistant.handle_command,
            args=(command,),
            kwargs={"source": "manual"},
            daemon=True,
        ).start()

    def push_to_talk(self):
        if self.assistant:
            self.assistant.push_to_talk()

    def test_speak(self):
        if self.assistant:
            threading.Thread(target=self.assistant.say, args=("Test voice. I can speak.",), daemon=True).start()

    def test_listen(self):
        if self.assistant:
            self.assistant.test_listen()

    def set_mic_device(self):
        value = self.mic_var.get().split(":", 1)[0].strip()
        Config.mic_device = value if value.isdigit() else None
        self.write(f"Microphone set to: {self.mic_var.get()}")
        if self.assistant:
            self.assistant.rebuild_voice()

    def toggle_meter(self):
        if self.meter_stream is not None:
            self.meter_stream.stop()
            self.meter_stream.close()
            self.meter_stream = None
            self.level_var.set(0)
            self.write("Mic meter stopped")
            return

        if sd is None:
            self.write("sounddevice is not installed")
            return

        def callback(indata, frames, callback_time, status):
            if status:
                logging.warning("Meter status: %s", status)
            level = float(np.sqrt(np.mean(np.square(indata.astype(np.float32))))) / 32768.0
            self.root.after(0, self.level_var.set, min(100, level * 500))

        try:
            self.meter_stream = sd.InputStream(
                samplerate=Config.sample_rate,
                channels=1,
                dtype="int16",
                device=mic_device_value(),
                callback=callback,
            )
            self.meter_stream.start()
            self.write("Mic meter started")
        except Exception as exc:
            self.write(f"Mic meter failed: {exc}")
            logging.exception("Mic meter failed")

    def refresh_model_status(self):
        whisper_status = "Whisper Urdu ready" if whisper_model_path().exists() else "Whisper Urdu missing"
        vosk_status = "Vosk EN ready" if Config.vosk_model_path.exists() else "Vosk EN missing"
        nlp_status = "DNN NLP ready" if Path(Config.nlp_model_path).exists() else "TF-IDF ML active"
        self.model_var.set(f"Models: {vosk_status} | {whisper_status} | {nlp_status}")

    def download_urdu_model(self):
        def worker():
            download_whisper_model(self.write)
            self.root.after(0, self.refresh_model_status)
            if self.assistant:
                self.assistant.rebuild_voice()

        threading.Thread(target=worker, daemon=True).start()

    def setup_check(self):
        lines = []
        checks = {
            "vosk": Model is not None and KaldiRecognizer is not None,
            "sounddevice": sd is not None,
            "pyttsx3": pyttsx3 is not None,
            "pyautogui": pyautogui is not None,
            "sklearn": TfidfVectorizer is not None and cosine_similarity is not None,
            "whisper package": whisper is not None,
            "Vosk English model": Config.vosk_model_path.exists(),
            "Whisper Urdu model": whisper_model_path().exists(),
            "Chrome path": bool(RPA().resolve_app("chrome")),
            "VS Code path": bool(RPA().resolve_app("vscode")),
            "Microphone devices": bool(list_input_devices()),
        }
        for name, ok in checks.items():
            lines.append(f"{name}: {'OK' if ok else 'MISSING'}")
        self.write("Setup check:\n" + "\n".join(lines))

    def set_intent(self, intent, confidence, method):
        self.root.after(0, self.intent_var.set, f"Intent: {intent} ({method})")
        self.root.after(0, self.confidence_var.set, f"Confidence: {confidence:.2f}")

    def write(self, message):
        self.root.after(0, self._write, message)

    def _write(self, message):
        self.log.insert("end", message + "\n")
        self.log.see("end")

    def set_status(self, message):
        self.root.after(0, self.status_var.set, message)

    def confirm(self, title, message):
        result = {"value": False}
        event = threading.Event()

        def ask():
            result["value"] = messagebox.askyesno(title, message)
            event.set()

        self.root.after(0, ask)
        event.wait()
        return result["value"]

    def close(self):
        if self.meter_stream is not None:
            self.meter_stream.stop()
            self.meter_stream.close()
            self.meter_stream = None
        if self.assistant:
            self.assistant.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


class Assistant:
    def __init__(self, gui=None, audio=True):
        self.gui = gui
        self.audio_enabled = audio
        self.stop_event = threading.Event()
        self.thread = None
        self.last_response = ""

        self.wake = WakeWord()
        self.nlp = NLP()
        self.rpa = RPA()
        self.memory = Memory()

        self.tts = TTSWorker()

        self.voice = None
        if self.audio_enabled:
            self.rebuild_voice()

    def start(self):
        if self.thread and self.thread.is_alive():
            return

        self.stop_event.clear()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.status("Stopped")

    def rebuild_voice(self):
        if not self.audio_enabled:
            return
        try:
            self.voice = HybridVoice(on_status=self.status)
            self.status("Audio ready")
        except Exception as exc:
            self.voice = None
            self.status(f"Audio unavailable: {exc}")
            logging.warning("Audio disabled: %s", exc)

    def status(self, message):
        if self.gui:
            self.gui.set_status(message)
            self.gui.write(f"[status] {message}")
        else:
            print(message)

    def say(self, text):
        self.last_response = text
        if self.gui:
            self.gui.write(f"AI: {text}")
        else:
            print(f"AI: {text}")

        self.tts.speak(text, wait=True)

    def is_urdu_request(self, text):
        text = text or ""
        roman_markers = ("kholo", "band", "batao", "chalao", "roko", "awaz", "tez", "kam", "dobara")
        return any("\u0600" <= char <= "\u06ff" for char in text) or any(marker in text for marker in roman_markers)

    def response(self, english, urdu, source_text=""):
        return urdu if self.is_urdu_request(source_text) else english

    def push_to_talk(self):
        threading.Thread(target=self._push_to_talk, daemon=True).start()

    def _push_to_talk(self):
        if self.voice is None:
            self.say("Audio is not available")
            return

        self.status("Push to talk listening")
        self.say("Listening")
        command = self.voice.listen(timeout=Config.command_seconds, prefer_urdu=True)
        if not command:
            self.say("I did not hear a command")
            self.status("Idle")
            return
        self.handle_command(command, source="voice")
        self.status("Idle")

    def test_listen(self):
        threading.Thread(target=self._test_listen, daemon=True).start()

    def _test_listen(self):
        if self.voice is None:
            self.say("Audio is not available")
            return

        self.status("Test listen active")
        text = self.voice.listen(timeout=Config.command_seconds, prefer_urdu=True)
        if text:
            self.log_heard(text)
            intent, confidence, method = self.nlp.predict(text)
            if self.gui:
                self.gui.set_intent(intent, confidence, method)
            self.say(f"I heard {text}")
        else:
            self.say("I did not hear anything")
        self.status("Idle")

    def loop(self):
        if self.voice is None:
            self.status("Audio is not available")
            return

        self.say("System online")
        if Config.require_wake_word:
            self.status("Listening for wake word")
        else:
            self.status("Listening for commands")

        while not self.stop_event.is_set():
            text = self.voice.listen(timeout=Config.listen_seconds)
            if self.stop_event.is_set():
                break
            if not text:
                continue

            self.log_heard(text)
            if not Config.require_wake_word:
                self.handle_command(text, source="voice")
                self.status("Listening for commands")
                continue

            if not self.wake.detect(text):
                continue

            self.say("Yes?")
            self.status("Listening for command")

            command = self.voice.listen(timeout=Config.command_seconds, prefer_urdu=True)
            if not command:
                self.status("No command heard")
                continue

            self.handle_command(command, source="voice")
            self.status("Listening for wake word")

    def log_heard(self, text):
        if self.gui:
            self.gui.write(f"Heard: {text}")
        else:
            print(f"Heard: {text}")

    def handle_command(self, command, source="voice"):
        command = normalize_text(command)
        self.log_heard(command)

        if command.startswith("forget "):
            target = command.replace("forget ", "", 1).strip()
            if self.memory.forget(target):
                self.say("I forgot that command")
            else:
                self.say("I could not find that command in memory")
            return

        recalled = self.memory.recall(command)
        if recalled:
            intent, confidence, method = recalled, 1.0, "memory"
        else:
            intent, confidence, method = self.nlp.predict(command)

        if self.gui:
            self.gui.write(f"Intent: {intent} ({confidence:.2f}, {method})")
            self.gui.set_intent(intent, confidence, method)

        if intent == "unknown":
            self.say("Command not understood")
            return

        success = self.execute(intent, command, source=source)
        if success:
            self.memory.learn(command, intent)

    def extract_target(self, text, intent):
        patterns = {
            "open_file": (
                "open file", "open folder", "open document", "file kholo", "folder kholo",
                "document kholo", "فائل کھولو", "فولڈر کھولو",
            ),
            "close_app": (
                "close", "band karo", "app band karo", "بند کرو", "ایپ بند کرو",
            ),
        }
        target = text
        for phrase in patterns.get(intent, ()):
            target = target.replace(phrase, " ")
        return normalize_text(target)

    def app_from_text(self, text):
        if "chrome" in text or "کروم" in text or "browser" in text:
            return "chrome"
        if "vscode" in text or "visual studio" in text or "vs code" in text or "code" in text:
            return "vscode"
        if "notepad" in text:
            return "notepad"
        if "calculator" in text or "کیلکولیٹر" in text:
            return "calculator"
        return ""

    def confirm_low_confidence(self, intent, command, source):
        if source == "manual" and self.gui:
            return self.gui.confirm("Confirm command", f"Run '{intent}' for: {command}?")

        self.say(f"I heard {command}. Should I run {intent}? Say confirm.")
        if self.voice is None:
            return False
        reply = self.voice.listen(timeout=4)
        return "confirm" in reply or "yes" in reply

    def confirm_dangerous(self, source):
        if source == "manual" and self.gui:
            return self.gui.confirm("Confirm shutdown", "Shutdown this computer in 5 seconds?")

        self.say("Shutdown is a dangerous command. Say confirm shutdown to continue.")
        if self.voice is None:
            return False
        reply = self.voice.listen(timeout=5)
        return "confirm shutdown" in reply or reply == "confirm"

    def execute(self, intent, text, source="voice"):
        handlers = {
            "open_chrome": lambda: self.rpa.open_app("chrome"),
            "open_vscode": lambda: self.rpa.open_app("vscode"),
            "open_notepad": lambda: self.rpa.open_app("notepad"),
            "open_calculator": lambda: self.rpa.open_app("calculator"),
            "open_explorer": lambda: self.rpa.open_app("explorer"),
            "play_music": self.rpa.play_music,
            "pause_media": lambda: self.rpa.media_key("playpause"),
            "volume_up": lambda: self.rpa.media_key("volumeup"),
            "volume_down": lambda: self.rpa.media_key("volumedown"),
            "screenshot": self.rpa.screenshot,
            "system_info": self.rpa.system_info,
            "mic_test": self.microphone_test,
            "close_window": self.rpa.close_window,
        }

        if intent == "cancel":
            self.say(self.response("Cancelled", "Theek hai, cancel kar diya.", text))
            return False
        if intent == "repeat":
            self.say(self.last_response or "Nothing to repeat yet")
            return True
        if intent == "time":
            now = time.strftime("%I:%M %p")
            self.say(self.response(now, f"Abhi waqt hai {now}", text))
            return True
        if intent == "date":
            today = time.strftime("%A, %B %d, %Y")
            self.say(self.response(today, f"Aaj tareekh hai {today}", text))
            return True
        if intent == "open_file":
            target = self.extract_target(text, intent)
            path = self.rpa.find_path(target)
            if not path:
                self.say(self.response("I could not find that file or folder", "Mujhe yeh file ya folder nahi mila.", text))
                return False
            ok, message = self.rpa.open_path(path)
            self.say(self.response(message, f"Khola ja raha hai {path.name}", text))
            return ok
        if intent == "close_app":
            app = self.app_from_text(text)
            if not app:
                self.say(self.response("Which app should I close?", "Kaunsi app band karni hai?", text))
                return False
            ok, message = self.rpa.close_app(app)
            self.say(self.response(message, f"{app} band kar diya.", text))
            return ok
        if intent == "shutdown":
            if not self.confirm_dangerous(source):
                self.say(self.response("Shutdown cancelled", "Shutdown cancel kar diya.", text))
                return False
            ok, message = self.rpa.shutdown()
            self.say(self.response(message, "Computer 5 seconds mein band ho jayega.", text))
            return ok

        handler = handlers.get(intent)
        if handler is None:
            self.say(self.response("Command not implemented", "Yeh command abhi implement nahi hai.", text))
            return False

        ok, message = handler()
        self.say(self.response(message, self.urdu_for_message(intent, message), text))
        return ok

    def urdu_for_message(self, intent, message):
        responses = {
            "open_chrome": "Chrome khol raha hoon.",
            "open_vscode": "VS Code khol raha hoon.",
            "open_notepad": "Notepad khol raha hoon.",
            "open_calculator": "Calculator khol raha hoon.",
            "open_explorer": "File Explorer khol raha hoon.",
            "play_music": "Music chala raha hoon.",
            "pause_media": "Media pause kar diya.",
            "volume_up": "Awaz tez kar di.",
            "volume_down": "Awaz kam kar di.",
            "screenshot": "Screenshot save kar diya.",
            "system_info": message,
            "mic_test": "Mic test save kar diya.",
            "close_window": "Active window band kar di.",
        }
        return responses.get(intent, message)

    def microphone_test(self):
        if self.voice is None:
            return False, "Audio is not available"

        path = CACHE_DIR / f"mic-test-{time.strftime('%Y%m%d-%H%M%S')}.wav"
        try:
            saved_path, samples = self.voice.record_wav(path, seconds=3)
        except Exception as exc:
            logging.exception("Microphone diagnostic failed")
            return False, f"Microphone test failed: {exc}"

        if samples <= 0:
            return False, "Microphone recorded no audio"

        return True, f"Microphone test saved {saved_path.name}"


def run_self_test():
    setup_logging()
    memory = Memory(APP_DIR / "cache" / "self-test-memory.json")
    memory.learn("open chrome", "open_chrome")
    assert memory.recall("Open, chrome!") == "open_chrome"
    assert WakeWord(["jarvis"]).detect("hey jarvis")
    assert not WakeWord(["jarvis"]).detect("jarvisian")

    nlp = NLP()
    tests = {
        "take a screenshot": "screenshot",
        "chrome kholo": "open_chrome",
        "کروم کھولو": "open_chrome",
        "وقت بتاؤ": "time",
        "آواز کم": "volume_down",
    }
    for phrase, expected in tests.items():
        intent, score, method = nlp.predict(phrase)
        assert intent == expected, (phrase, intent, score, method)

    print("Self-test passed")


def run_diagnostics(include_mic=False):
    setup_logging()
    print(f"Python: {sys.executable}")
    print(f"App dir: {APP_DIR}")
    print(f"Vosk EN model: {Config.vosk_model_path} exists={Config.vosk_model_path.exists()}")
    print(f"Whisper cache: {Config.whisper_cache_dir}")

    checks = {
        "numpy": np is not None,
        "vosk": Model is not None and KaldiRecognizer is not None,
        "sounddevice": sd is not None,
        "pyttsx3": pyttsx3 is not None,
        "pyautogui": pyautogui is not None,
        "sklearn": TfidfVectorizer is not None and cosine_similarity is not None,
        "whisper": whisper is not None,
        "sentence_transformers": SentenceTransformer is not None,
    }
    for name, ok in checks.items():
        print(f"{name}: {'ok' if ok else 'missing'}")

    nlp = NLP()
    print(f"NLP semantic_ready={nlp.semantic_ready} ml_ready={nlp.ml_ready}")
    for phrase in ("open chrome", "chrome kholo", "کروم کھولو", "وقت بتاؤ", "سکرین شاٹ لو"):
        print(f"NLP {phrase!r}: {nlp.predict(phrase)}")

    tts = TTSWorker()
    tts.speak("Diagnostic voice test. I can speak.", wait=True)
    print("TTS: attempted")

    if sd is not None:
        print("Audio devices:")
        print(sd.query_devices())

    if include_mic:
        voice = Voice(on_status=print)
        path, samples = voice.record_wav(CACHE_DIR / "diagnostic-mic.wav", seconds=3)
        print(f"Mic WAV: {path} samples={samples}")
        heard = voice.listen(timeout=4)
        print(f"Vosk heard: {heard!r}")


def main():
    parser = argparse.ArgumentParser(description="Offline voice assistant")
    parser.add_argument("--self-test", action="store_true", help="Run quick checks and exit")
    parser.add_argument("--diagnostics", action="store_true", help="Check local libraries, NLP, TTS, and devices")
    parser.add_argument("--mic-test", action="store_true", help="Include a live 3-second microphone test")
    parser.add_argument("--no-audio", action="store_true", help="Start GUI without microphone listener")
    args = parser.parse_args()

    setup_logging()

    if args.self_test:
        run_self_test()
        return
    if args.diagnostics:
        run_diagnostics(include_mic=args.mic_test)
        return

    gui = Dashboard()
    assistant = Assistant(gui=gui, audio=not args.no_audio)
    gui.attach(assistant)

    if not args.no_audio:
        assistant.start()

    gui.run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
