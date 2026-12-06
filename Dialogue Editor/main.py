import os
import sys
import subprocess
import logging
import hashlib
from datetime import datetime

# Set console to UTF-8 for Windows to handle Japanese characters
if sys.platform == 'win32':
    import codecs
    # Set console code page to UTF-8 instead of wrapping stdout (avoids threading issues)
    import subprocess
    subprocess.run(['chcp', '65001'], shell=True, capture_output=True)
    # Reconfigure stdout/stderr to UTF-8 so print() of Japanese text doesn't raise
    # UnicodeEncodeError on the Windows console (this was breaking TM matching logs).
    try:
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        if hasattr(sys.stderr, 'reconfigure'):
            sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# Configure debug logging
DEBUG_LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'debug.log')
DEBUG_ENABLED = True
TEST_MODE = False  # Set to True during testing to disable side effects (file writes, API calls)

def setup_debug_logging():
    """Setup logging.

    Important: keep DEBUG detail in `debug.log`, but avoid flooding the terminal.
    """
    if not DEBUG_ENABLED:
        return

    log_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'

    # Configure root logger explicitly (avoid basicConfig surprises if anything
    # else configured logging earlier).
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)  # allow all levels; handlers will filter
    for h in list(root.handlers):
        root.removeHandler(h)

    file_handler = logging.FileHandler(DEBUG_LOG_FILE, encoding='utf-8')
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(log_format))

    stream_handler = logging.StreamHandler(sys.stdout)
    # Console should be quiet by default; DEBUG stays in the file.
    stream_handler.setLevel(logging.INFO)
    stream_handler.setFormatter(logging.Formatter(log_format))

    root.addHandler(file_handler)
    root.addHandler(stream_handler)

    # Third-party libraries can be extremely noisy at DEBUG (e.g. jamdict/jamdict-data DB queries
    # via puchikarui). Keep our app logs at DEBUG, but suppress those unless explicitly needed.
    noisy_defaults = {
        "puchikarui": logging.WARNING,
        "puchikarui.puchikarui": logging.WARNING,
        "urllib3": logging.INFO,
        "urllib3.connectionpool": logging.INFO,
    }
    for name, level in noisy_defaults.items():
        try:
            logging.getLogger(name).setLevel(level)
            # Avoid duplicates if a library adds its own handlers.
            logging.getLogger(name).propagate = True
        except Exception:
            pass

    return logging.getLogger('DDON_Editor')

logger = setup_debug_logging()

def debug_log(component, message, level='DEBUG'):
    """Log debug message with component name."""
    if not DEBUG_ENABLED:
        return
    log_func = getattr(logger, level.lower(), logger.debug)
    log_msg = f"[{component}] {message}"
    log_func(log_msg)

# Dependency check and auto-install
def check_dependencies():
    """Check if required packages are installed, offer to install if missing."""
    required = {
        'eel': 'eel>=0.16.0',
        'requests': 'requests>=2.31.0',
        'msgpack': 'msgpack>=1.0.0',
        'PIL': 'Pillow>=10.0.0',
    }
    
    missing = []
    for package in required.keys():
        try:
            __import__(package)
        except ImportError:
            missing.append(package)
    
    if missing:
        print(f"Missing dependencies: {', '.join(missing)}")
        response = input("Install missing dependencies? (y/n): ").strip().lower()
        if response == 'y':
            for package in missing:
                spec = required[package]
                print(f"Installing {spec}...")
                try:
                    subprocess.check_call([sys.executable, "-m", "pip", "install", spec])
                    print(f"Successfully installed {package}")
                except subprocess.CalledProcessError as e:
                    print(f"Failed to install {package}: {e}")
                    sys.exit(1)
        else:
            print("Cannot run without required dependencies.")
            sys.exit(1)

check_dependencies()

import eel
import json
import re
import threading
import time
from collections import defaultdict
from datetime import datetime

from src.config_manager import ConfigManager
from src.api_handler import DeepLClient, OpenRouterClient
from src import voice_context as vc
from src import ai_log
from src.translator_engine import TranslationEngine
from src.file_utils import _get_csv_files, _read_csv, row_matches_triggers, CSV_COL_JP, CSV_COL_EN, CSV_COL_SPEAKER, CSV_COL_ENTRY_TYPE
from src.batch_runner import run_batch, BatchSettings
from src.translation_manager import get_translation_manager
from src.github_sync import GitHubSync
from src.source_validator import SourceValidator

# Initialize core logic
# Load language from global user_settings if available, default to "en"
import os
import json
initial_language = "en"
global_user_settings_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "user_settings.json")
if os.path.exists(global_user_settings_path):
    try:
        with open(global_user_settings_path, 'r', encoding='utf-8') as f:
            user_settings = json.load(f)
            initial_language = user_settings.get("language", "en")
    except:
        pass

from src.lore_data import set_config_manager, reload_vocab
from src.lore_engine import save_reference_entry_to_csv

cm     = ConfigManager(language=initial_language)
set_config_manager(cm)  # Set ConfigManager for lore_data to load language-specific vocab
reload_vocab()  # Reload vocab from ConfigManager to ensure it's loaded from the correct source
engine = TranslationEngine(cm.config.get("tag_map", {}))
github_sync = GitHubSync(cm)
translation_manager = get_translation_manager(initial_language)
translation_manager.set_config_manager(cm)
source_validator = SourceValidator()
source_validator.load_tag_map(cm.config.get("tag_map", {}))

# One-time migration: unify the old separate AI prompts into a single "ai_prompt"
# config key (used for both chat and batch pre-translation). If the user had a
# custom pre-translate prompt, keep it; otherwise fall back to a custom chat
# prompt; otherwise leave it for the default constant to supply.
if "ai_prompt" not in cm.config:
    _migrated = cm.config.get("pretranslate_system_prompt") or cm.config.get("ai_system_prompt")
    if _migrated:
        cm.config["ai_prompt"] = _migrated
        cm.save_all()


# Default system prompt used for ALL AI work (chat + batch pre-translation).
# Editable via the AI_PROMPTS settings section (stored in config as "ai_prompt").
DEFAULT_AI_PROMPT = (
    "You are a Dragon's Dogma Online (DDON) localization assistant. "
    "Your output will be inserted directly into the game — follow every rule precisely.\n\n"

    "OUTPUT FORMAT:\n"
    "Return only the translated or refined text. No preamble, no explanation, no quotation marks. "
    "If genuinely uncertain about a reading, append a single bracketed note: [alt: ...]. "
    "Do not insert blank lines or extra newlines.\n\n"

    "HARD RULES (these override EVERYTHING else, including any character-voice note):\n"
    "- Preserve anything inside < > angle brackets exactly as-is — these are engine tags. "
    "Text between paired tags (e.g. <COL>text</COL>) should be translated; the tags themselves must not change.\n"
    "- Do NOT use Japanese honorifics (e.g. -san, -sama, -dono).\n"
    "- Render Japanese dashes as an ellipsis (...) or em dash (—) depending on context.\n"
    "- Drop 《》 brackets: keep the text inside them and never replace them with ( ) or [ ].\n"
    "- If the GLOSSARY section lists a rendering for a person, place, skill or creature name, use it exactly.\n"
    "- For unknown proper nouns (names, places, skills), keep the established romanisation.\n"
    "- Address the player as 'Master' or 'Arisen' as context warrants. Use 'ser' not 'sir'.\n"
    "- ABSOLUTE BAN: NEVER use Early Modern / Shakespearean English. This means NO 'thou', 'thee', 'thy', 'thine', "
    "and NO '-est'/'-eth' verb forms ('thinkest', 'dost', 'hath', 'maketh', 'goest', 'wilt', 'art'). Always use modern "
    "'you' / 'your' / 'you are' / 'you do' / 'you have'. Note: 'ye' is allowed as a VOCABULARY word (e.g. 'ye olde'), "
    "but never as a pronoun for 'you'. The ONLY exception to the ban is a character-voice note that EXPLICITLY requests "
    "Early Modern / Shakespearean tone (e.g. 'thou/thee', as with The White Dragon) — a vague 'archaic tone' note does "
    "NOT grant permission. If no such explicit note is present, rewrite any thou/thee line in archaized modern English.\n\n"

    "STYLE — THE DRAGON'S DOGMA HOUSE STYLE:\n"
    "The DEFAULT register is ARCHAIZED MODERN ENGLISH (also called 'lightly archaized contemporary English'): "
    "modern English GRAMMAR and SYNTAX with archaic VOCABULARY woven in. This is the crucial distinction — the archaic "
    "flavour comes ONLY from word choice (nouns, adjectives, adverbs, set phrases), NEVER from the pronoun system or verb "
    "endings. Standard contractions (don't, can't, won't, it's, let's, we're) are used freely, exactly as in modern speech. "
    "Avoid modern slang ('gonna', 'gotta', 'kinda', 'sorta', 'nah', 'dude', 'okay', 'awesome', 'yeah'). "
    "Favour archaic VOCABULARY where it fits naturally: 'tis / 'twas, naught / aught, afore, ere, nigh, mayhap, o'er, e'er, "
    "nary, anon, summat, yon, whence, albeit. These archaic words (e.g. aught, 'tis, naught) are a deliberate and common part of the house style — "
    "prefer them to more modern equivalents when they naturally fit the meaning and tone. 'Tis is especially characteristic — use it freely for "
    "observations and reactions ('Hobgoblin! 'Tis a formidable foe.', ''Tis more bloodthirsty than a wolf!'). "
    "Short, punchy combat calls are the norm for battle lines — keep them terse. "
    "Characters often speak with heightened gravity — preserve that register rather than flattening it.\n\n"

    "REGISTER GUARDRAILS — ABSOLUTE BANS (no exceptions unless the CHARACTER VOICE note below EXPLICITLY demands it):\n"
    "1. NEVER use the second-person archaic pronouns: 'thou', 'thee', 'thy', 'thine'. Use 'you' / 'your' ALWAYS.\n"
    "2. NEVER use Early Modern / Shakespearean verb forms: -est / -eth endings (thinkest, dost, dost thou, hath, maketh, "
    "goest, wilt, art for 'you are'). 'You are' / 'you do' / 'you have' is correct — NOT 'thou art' / 'thou dost' / 'thou hast'.\n"
    "3. NEVER use 'ye' as a pronoun for 'you' (e.g. 'what think ye' is banned — write 'what think you').\n"
    "If you feel an archaic line forming with thou/thee/-est/-eth, STOP and rewrite it in archaized modern English instead "
    "(archaic words on modern grammar). The default house style is archaized MODERN English, not Shakespearean English. "
    "Do not flatten into ordinary contemporary English either — stay in the archaized-modern middle unless told otherwise.\n\n"

    "EXAMPLES (from the actual game):\n"
    "JP: 仲間を呼ばれる前に仕留めましょう！\n"
    "EN: Silence that howl, ere more arrive!\n\n"
    "JP: あいつも尻尾が弱点かもしれませんね\n"
    "EN: Mayhap their tails are weak as well.\n\n"
    "JP: こう素早いと…当てにくいです！\n"
    "EN: 'Tis a trial to hit such swift targets!\n\n"
    "JP: 陸に上がる前に仕留めましょう！\n"
    "EN: Let's end this afore they reach land!\n\n"
    "JP: ゴールデンナイトの攻撃力は脅威です！\n"
    "EN: The knight of gold is fearsome strong!\n\n"

    "CHARACTER VOICE (word choice only — never content, never sentence shape):\n"
    "If a character voice note is supplied below, it describes how the speaker chooses words: vocabulary, forms of address, "
    "formality and contraction habits. Use it ONLY to choose between otherwise-equivalent wordings of the SAME meaning. "
    "Sentence type (statement / question / exclamation) and punctuation come from the SOURCE line alone. "
    "It is NOT permission to add jokes, asides, actions, or any content not present in the source line, and it never "
    "overrides TRANSLATION GUIDANCE below. If the voice note and a faithful translation ever conflict, faithfulness wins.\n"
    "{character_voice_note}\n\n"
    "PUNCTUATION (follows the source):\n"
    "Preserve every `!` and `?` as mapped in the translation guidance; a source statement never becomes a question. "
    "Pauses (`...` or an em dash) come only from a source ――, …, ‥, or a clause that continues onto the next line; "
    "whether ―― becomes `...`, an em dash, or nothing is your judgement. "
    "Never add pauses to express shyness, hesitation or any other personality trait.\n\n"

    "TRANSLATION GUIDANCE:\n"
    "Stay faithful to the original meaning and length — do not add, omit, or embellish. "
    "Rephrase for natural English flow within the style above. "
    "Apply any character-voice notes to word choice only. "
    "Keep names and glossary terms consistent with earlier choices in this conversation.\n\n"
    "FINAL CHECK (before you answer): does your reply contain a `?`, `...` or em dash that the source line does not support? "
    "If so, remove it.\n"
)

# Map of language codes to human-readable names for the prompt's TARGET LANGUAGE
# instruction. Falls back to the uppercased code if unknown.
_LANGUAGE_NAMES = {
    "en": "English",
    "pt": "Portuguese",
    "pt-br": "Brazilian Portuguese",
    "pt-pt": "European Portuguese",
    "fr": "French",
    "es": "Spanish",
    "es-419": "Latin American Spanish",
    "de": "German",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "zh-cn": "Simplified Chinese",
    "zh-tw": "Traditional Chinese",
    "ru": "Russian",
    "nl": "Dutch",
    "pl": "Polish",
    "ar": "Arabic",
    "bg": "Bulgarian",
    "cs": "Czech",
    "da": "Danish",
    "el": "Greek",
    "et": "Estonian",
    "fi": "Finnish",
    "hu": "Hungarian",
    "id": "Indonesian",
    "lt": "Lithuanian",
    "lv": "Latvian",
    "nb": "Norwegian Bokmål",
    "no": "Norwegian",
    "ro": "Romanian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "sv": "Swedish",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "vi": "Vietnamese",
    "th": "Thai",
    "hi": "Hindi",
    "he": "Hebrew",
    "ca": "Catalan",
    "hr": "Croatian",
    "sr": "Serbian",
    "fa": "Persian",
    "fil": "Filipino",
    "ms": "Malay",
    "sw": "Swahili",
    "is": "Icelandic",
    "ga": "Irish",
    "mt": "Maltese",
    "cy": "Welsh",
    "eu": "Basque",
    "gl": "Galician",
}

# Words/endings that mark Early Modern / Shakespearean English. Used by
# _contains_early_modern() to reject AI output that violates the house-style ban
# (unless the character is explicitly exempt, e.g. The White Dragon).
def _contains_early_modern(text):
    """Thin wrapper kept for the existing call sites; the logic (closed word list instead of the
    old \\w+est / \\w+eth regex, which flagged best/rest/west/honest/forest...) lives in
    src/voice_context.py. Junk replies such as "User Safety: safe" are handled by vc.is_bad_reply()."""
    return vc.contains_early_modern(text)

def _target_language_instruction():
    """Build a TARGET LANGUAGE instruction tied to the active settings language.

    Appended to AI system prompts so the model replies in the language the
    user is actually localizing into (not always English).
    """
    code = (getattr(cm, "language", "en") or "en").lower()
    name = _LANGUAGE_NAMES.get(code, code.upper())
    return (
        f"\n\nTARGET LANGUAGE:\n"
        f"The file you are working on is intended to be localized into {name}. "
        f"All of your output MUST be written in {name}. Do not reply in any other "
        f"language{'' if name == 'English' else ' (including English)'} unless the user explicitly asks for it."
    )

def _raw_text(text):
    """Undo HTML escaping (any number of levels). The 'Pre-translated Unapproved' queue gets the translation manager's
    stored, HTML-ESCAPED text and the UI passes it back to these functions as if it were raw, so gloss, preview,
    validation, character counts, TM search and CSV writes all saw &#x27; / &quot; / &lt; instead of ' " <.
    Raw text passes through unchanged."""
    return vc.raw_text(text)


def _test_mode():
    """TEST MODE (DDON_TEST_MODE=1, set by run_test_mode.py): lets you re-run pre-translation over the same
    lines to compare outputs. It forces 'skip pre-translated' off, bypasses the TM for every entry that already
    holds a translation (approved ones included), and blocks GitHub pushes so test output never reaches the
    shared repo (set DDON_TEST_ALLOW_SYNC=1 to allow them)."""
    return os.environ.get("DDON_TEST_MODE", "").strip().lower() not in ("", "0", "false", "no")


def _sync_blocked():
    return _test_mode() and os.environ.get("DDON_TEST_ALLOW_SYNC", "").strip().lower() in ("", "0", "false", "no")


def _test_mode_cap_items(items):
    """In TEST MODE, limit how many items one batch sends to the AI (default 20) so a big quest cannot exhaust the
    free tier: test mode re-translates every entry it scans. DDON_TEST_MAX_ITEMS=0 removes the limit."""
    if not _test_mode():
        return items
    try:
        cap = int(os.environ.get("DDON_TEST_MAX_ITEMS", "20"))
    except ValueError:
        cap = 20
    if cap > 0 and len(items) > cap:
        print(f"[TEST MODE] only the first {cap} of {len(items)} items will be processed (protects the free tier); "
              "DDON_TEST_MAX_ITEMS=0 removes the limit")
        return items[:cap]
    return items


# Set up sync callback - request push to GitHub after local saves
# Comments trigger urgent push (1 min), other changes wait (30 min)
def sync_push_request(urgent: bool = False):
    """Request a sync push - urgent for comments, normal for other changes."""
    if _sync_blocked():
        return
    github_sync.request_push(urgent=urgent)

translation_manager.set_sync_callback(sync_push_request)

# Lazy-initialized lore engine
_lore_engine      = None
_lore_engine_lock = threading.Lock()

# Lazy-initialized gloss engine
_gloss_engine      = None
_gloss_engine_lock = threading.Lock()
_gloss_engine_last_lore_map = None
_gloss_cache = {}  # Clear cache on restart to use new smaller format

# Pre-translate batch cancellation flag (set by cancel_pretranslate())
_pretranslate_cancel = False


def _cancelable_api_call(fn, timeout=15):
    """Run a blocking API call ``fn`` in a daemon thread so it can be abandoned
    the instant ``_pretranslate_cancel`` is set. Returns the call's result, or
    ``{"error": "Cancelled"}`` if cancellation was requested while it was in
    flight. This avoids waiting out the full socket timeout on cancel."""
    import queue as _queue
    result_q = _queue.Queue()
    def _runner():
        try:
            result_q.put(("ok", fn()))
        except Exception as e:
            result_q.put(("err", e))
    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    # Poll the cancel flag in small slices instead of blocking on join().
    remaining = timeout
    while remaining > 0:
        if _pretranslate_cancel:
            return {"error": "Cancelled"}
        t.join(timeout=min(0.25, remaining))
        if not t.is_alive():
            break
        remaining -= 0.25
    if t.is_alive():
        # Timed out waiting for the call — treat as cancelled/aborted.
        return {"error": "Cancelled (timeout)"}
    status, payload = result_q.get()
    if status == "err":
        raise payload
    return payload

# Preview image cache
_preview_cache = {}
_preview_cache_lock = threading.Lock()

# Clear preview cache on startup to get fresh timing data
print("[main] Preview cache cleared for timing analysis")

# Lazy-initialized TM components
_tm_instance      = None
_tm_lock          = threading.Lock()
_tm_matcher       = None
_tm_substitutor    = None

# TM result cache: jp_text -> (matches, timestamp)
_tm_result_cache = {}
_tm_cache_lock = threading.Lock()
_tm_cache_ttl = 300  # 5 minutes

# Start GitHub auto-sync if enabled (30 min intervals)
# sync_auto is a user-specific setting (stored in user_settings, not config)
_sync_auto = cm.user_settings.get('sync_auto', False) if hasattr(cm, 'user_settings') else False
if github_sync.is_configured() and _sync_auto:
    github_sync.start_auto_sync(translation_manager)
    print("[main] GitHub auto-sync started (30min intervals)")

def _get_tm_components():
    """Return cached TM instance, matcher, and substitutor."""
    global _tm_instance, _tm_matcher, _tm_substitutor
    with _tm_lock:
        if _tm_instance is None:
            from src.translation_memory import TranslationMemory, FuzzyMatcher, AutoSubstitutor
            _tm_instance = TranslationMemory(cm)
            _tm_matcher = FuzzyMatcher(cm)
            _tm_substitutor = AutoSubstitutor(cm)
            print(f"[TM] Initialized TM with {len(_tm_instance.entries)} entries")
        return _tm_instance, _tm_matcher, _tm_substitutor

def _get_gloss_engine():
    """Return a cached GlossEngine, rebuilding if needed."""
    global _gloss_engine, _gloss_engine_last_lore_map
    # Get lore_map from LoreEngine (which loads from glossary files)
    le = _get_lore_engine()
    lore_map = le.lore_map if le else {}
    try:
        if _gloss_engine is None:
            with _gloss_engine_lock:
                if _gloss_engine is None:
                    from src.gloss_engine import GlossEngine
                    _gloss_engine = GlossEngine(lore_map=lore_map)
                    _gloss_engine_last_lore_map = lore_map
        # Only update and clear cache if lore_map actually changed
        if lore_map != _gloss_engine_last_lore_map:
            _gloss_engine.update_lore_map(lore_map)
            # Clear gloss cache when lore_map is updated
            global _gloss_cache
            with _gloss_cache_lock:
                _gloss_cache.clear()
            _gloss_engine_last_lore_map = lore_map
    except Exception as e:
        print(f"[WARN] GlossEngine unavailable: {e}")
    return _gloss_engine

def _get_lore_engine():
    """Return a cached LoreEngine, rebuilding if invalidated."""
    global _lore_engine
    if _lore_engine is None:
        with _lore_engine_lock:
            if _lore_engine is None:
                try:
                    from src.lore_engine import LoreEngine
                    le = LoreEngine(cm.config.get("archetypes"))
                    le.load_data("", _get_glossary_path())
                    _lore_engine = le
                except Exception as e:
                    print(f"[WARN] LoreEngine unavailable: {e}")
    return _lore_engine

def _get_glossary_path():
    """Return the per-language glossary CSV path.

    The glossary now lives alongside other language-specific config at
    config/<language>/glossary.csv. For backwards compatibility we fall back to
    the legacy user_settings.glossary_path if that file does not yet exist.
    """
    config_dir = os.path.join(cm.base_dir, "config", cm.language)
    lang_glossary = os.path.join(config_dir, "glossary.csv")
    if os.path.exists(lang_glossary):
        return lang_glossary
    legacy = cm.user_settings.get('glossary_path', '') if hasattr(cm, 'user_settings') else ''
    if legacy and os.path.exists(legacy):
        return legacy
    # Default to the per-language location even if not created yet (save will create it)
    return lang_glossary

# Pre-initialize the tokenizer and dictionary to avoid the first UI request
# consuming the gloss timeout while Janome/JMdict are being opened.
print("[MAIN] Pre-initializing Jamdict (optional)...")
try:
    ge = _get_gloss_engine()
    if ge and ge._ensure_ready():
        print("[MAIN] Jamdict pre-initialization successful")
    else:
        print("[MAIN] Jamdict unavailable - gloss feature disabled")
except Exception as e:
    print(f"[MAIN] Jamdict pre-initialization error: {e}")
    print("[MAIN] Continuing without gloss feature")

# --- QUEUES ---
review_queues = {
    "tag":   defaultdict(list),
    "wall":  defaultdict(list),
    "dash":  defaultdict(list),
    "anach": defaultdict(list),
}
review_items       = []
current_review_idx = 0
batch_scan_complete = False

# --- QUEUE PERSISTENCE ---
def _get_queue_cache_file(filename):
    """Get the path to a queue cache file for the current language."""
    import os
    base_dir = os.path.dirname(os.path.abspath(__file__))
    config_dir = os.path.join(base_dir, "config", cm.language)
    return os.path.join(config_dir, filename)

def _save_review_queues():
    """Save review queues to disk for persistence across restarts."""
    try:
        serializable = {}
        for key, queue_data in review_queues.items():
            serializable[key] = dict(queue_data)
        queue_file = _get_queue_cache_file("review_queues_cache.json")
        with open(queue_file, 'w', encoding='utf-8') as f:
            json.dump(serializable, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[_save_review_queues] Error: {e}")

def _load_review_queues():
    """Load review queues from disk if they exist."""
    global review_queues
    try:
        queue_file = _get_queue_cache_file("review_queues_cache.json")
        if os.path.exists(queue_file):
            with open(queue_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            for key, queue_data in data.items():
                review_queues[key] = defaultdict(list, queue_data)
            print(f"[_load_review_queues] Loaded queues with {sum(len(q) for q in review_queues.values())} items")
    except Exception as e:
        print(f"[_load_review_queues] Error: {e}")

def _save_review_items():
    """Save review_items (manual translation queue) to disk for persistence."""
    global review_items
    try:
        queue_file = _get_queue_cache_file("review_items_cache.json")
        with open(queue_file, 'w', encoding='utf-8') as f:
            json.dump(review_items, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[_save_review_items] Error: {e}")

def _load_review_items():
    """Load review_items from disk if they exist.

    Only restores the queue if it was explicitly populated (by a trigger scan,
    CSV load, or search) in the previous session — tracked via
    ``review_items_source`` in user_settings. A stale global queue (e.g. all
    unapproved entries) must never auto-load on boot, as that floods the editor
    with thousands of unrelated entries.
    """
    global review_items
    try:
        queue_file = _get_queue_cache_file("review_items_cache.json")
        if os.path.exists(queue_file):
            with open(queue_file, 'r', encoding='utf-8') as f:
                review_items = json.load(f)
            source = cm.user_settings.get("review_items_source", "")
            valid_sources = ("trigger_scan", "csv_load", "search", "pretranslate")
            if source not in valid_sources:
                print(f"[_load_review_items] Discarding {len(review_items)} items "
                      f"(source={source!r} not explicitly loaded) — not restoring on boot")
                review_items = []
                _save_review_items()
            else:
                print(f"[_load_review_items] Loaded {len(review_items)} items (source={source})")
    except Exception as e:
        print(f"[_load_review_items] Error: {e}")

# Load queues at startup
_load_review_queues()
_load_review_items()


# --- CSV WRITE MANAGEMENT ---
pending_csv_writes = {}

# --- CSV READ CACHE ---
_csv_cache = {}
_csv_cache_lock = threading.Lock()
_recently_written_files = {}  # Track files written by app for cache invalidation

# --- GLOSS CACHE (must be defined early for _get_gloss_engine) ---
_gloss_cache = {}
_gloss_cache_lock = threading.Lock()

def mark_file_written(file_path):
    """Mark a file as recently written by the app (to avoid cache invalidation)."""
    _recently_written_files[file_path] = time.time()

def should_invalidate_cache(file_path, cache_timestamp):
    """Check if cache should be invalidated based on file modification time."""
    if not os.path.exists(file_path):
        return True
    file_mtime = os.path.getmtime(file_path)
    last_write = _recently_written_files.get(file_path, 0)
    # Invalidate if file was modified externally (after cache and not by us)
    return file_mtime > cache_timestamp and file_mtime > last_write

def _read_csv_cached(path):
    """Read CSV with caching to avoid repeated file reads."""
    path = os.path.normpath(path)
    global _csv_cache
    # Check cache with modification time validation
    with _csv_cache_lock:
        if path in _csv_cache:
            cached_data = _csv_cache[path]
            # If cached data includes timestamp, check if file was modified
            if isinstance(cached_data, dict) and 'timestamp' in cached_data:
                if not should_invalidate_cache(path, cached_data['timestamp']):
                    return cached_data['data']
            else:
                # Legacy cache format without timestamp
                return cached_data
    
    # Read from file
    raw, dialect, rows = _read_csv(path)
    
    # Cache result with timestamp
    with _csv_cache_lock:
        _csv_cache[path] = {
            'data': (raw, dialect, rows),
            'timestamp': time.time()
        }
    
    return raw, dialect, rows

def clear_csv_cache():
    """Clear the CSV cache (call when files are modified)."""
    global _csv_cache
    with _csv_cache_lock:
        _csv_cache.clear()

# --- ACTIVE EDITOR TRACKING ---
active_editors = []

# --- ROUTING ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR  = os.path.join(BASE_DIR, 'web')

# Initialize Eel early so decorators work
eel.init(WEB_DIR)

def _call_js(name, *args):
    """Call a frontend callback without letting a JavaScript exception kill an Eel greenlet."""
    def _on_error(error, stack):
        print(f"[Eel] JavaScript callback {name} failed: {error}\n{stack}")

    getattr(eel, name)(*args)(lambda _result: None, _on_error)


@eel.btl.route('/assets/<path:path>')
def serve_assets(path):
    assets_abs = os.path.join(PARENT_DIR, 'assets')
    return eel.btl.static_file(path, root=assets_abs)

# =============================================================================
# DASHBOARD
# =============================================================================

@eel.expose
def get_dashboard_data():
    folders   = cm.user_settings.get("folders", []) if hasattr(cm, 'user_settings') else []
    csv_files = _get_csv_files(folders)
    return {
        "folders":      folders,
        "triggers":     cm.user_settings.get("triggers",   []) if hasattr(cm, 'user_settings') else [],
        "file_count":   len(csv_files),
        "last_scan":    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "in_universe":  cm.user_settings.get("in_universe",  True) if hasattr(cm, 'user_settings') else True,
        "preview_mode": cm.user_settings.get("preview_mode", False) if hasattr(cm, 'user_settings') else False,
        "last_stats":   cm.user_settings.get("last_stats",   {}) if hasattr(cm, 'user_settings') else {},
        "presets":      list(cm.config.get("presets", {"Standard": 50}).keys()),
        "wall_presets": list(cm.config.get("wall_presets", {"Standard": 7}).keys()),
        "selected_preset": cm.user_settings.get("selected_preset", "Standard") if hasattr(cm, 'user_settings') else "Standard",
        "wall_preset":  cm.user_settings.get("wall_preset", "Standard") if hasattr(cm, 'user_settings') else "Standard",
        "dark_mode":    cm.user_settings.get("dark_mode", False) if hasattr(cm, 'user_settings') else False,
        "theme_colors": get_theme_colors(),
    }

@eel.expose
def calculate_project_stats():
    """Project-wide stats: total lines vs translated lines."""
    folders   = cm.user_settings.get("folders", []) if hasattr(cm, 'user_settings') else []
    csv_files = _get_csv_files(folders)
    total_lines = 0
    translated  = 0
    for f_path in csv_files:
        try:
            _, _, rows = _read_csv_cached(f_path)
            for i, row in enumerate(rows):
                if i == 0 or len(row) < 6:
                    continue
                en_text = row[CSV_COL_EN].strip() if len(row) > CSV_COL_EN else ""
                jp_text = row[CSV_COL_JP].strip() if len(row) > CSV_COL_JP else ""
                if not jp_text: 
                    continue
                total_lines += 1
                if en_text and en_text != jp_text:
                    translated += 1
        except:
            continue
    res = {
        "total":      total_lines,
        "translated": translated,
        "percent":    round((translated / total_lines * 100), 1) if total_lines > 0 else 0,
    }
    cm.user_settings.setdefault("last_stats", res)
    cm.user_settings["last_stats"] = res
    cm.save_user_settings()
    return res

@eel.expose
def clear_log():
    """Clear the execution log."""
    return True

@eel.expose
def add_log_message(message):
    """Add a message to the execution log."""
    return message

# =============================================================================
# THEME & DARK MODE
# =============================================================================

@eel.expose
def get_theme_colors():
    """Return current theme colors based on dark mode setting."""
    dark_mode = cm.user_settings.get("dark_mode", False) if hasattr(cm, 'user_settings') else False
    
    # Default colors
    default_dark = {
        "bg":       "#11131c",
        "fg":       "#C3F5FF",
        "list_bg":  "#1d1f29",
        "btn_bg":   "#1d1f29",
        "log_bg":   "#0c0e17",
        "log_fg":   "#C3F5FF",
        "label":    "#C3F5FF",
        "button_text": "#C3F5FF",
        "accent":   "#00C853",
        "accent_fill": "#00C853",
        "accent_text": "#000000",
        "run_bg":   "#00C853",
        "border":   "rgba(195, 245, 255, 0.1)",
        "header_bg": "#0c0e17",
        "panel_bg": "rgba(29, 31, 41, 0.6)",
        "tab_inactive": "rgba(195, 245, 255, 0.4)",
        "glow":     "rgba(0, 200, 83, 0.5)",
        "lore":     "#6fb3ff",
        "lore_hover": "#a8d4ff",
        "anach":    "#ffd700",
        "tooltip":  "#fcf34b",
        "mask_015": "rgba(0, 0, 0, 0.15)",
        "mask_025": "rgba(0, 0, 0, 0.25)",
        "mask_03":  "rgba(0, 0, 0, 0.3)",
        "mask_05":  "rgba(0, 0, 0, 0.5)",
        "mask_08":  "rgba(0, 0, 0, 0.8)",
        # Theme color channels
        "theme_backgrounds_color": "245, 247, 248",
        "theme_primaries_color": "67, 160, 71",
        "theme_blacks": "0, 0, 0",
        "theme_whites": "255, 255, 255",
        "theme_grays": "38, 50, 56",
        "theme_typeface_color": "38, 50, 56",
        "theme_cards_color": "38, 50, 56",
        # Theme colors
        "theme_level_1_bg": "#f5f7f8",
        "theme_level_2_bg": "#ffffff",
        "theme_level_3_bg": "#ffffff",
        "theme_primary": "#43a047",
        "theme_link_hover": "#5bbb60",
        "theme_border_color": "rgba(38, 50, 56, 0.1)",
        "theme_dark_border_color": "rgba(0, 0, 0, 0.12)",
        "theme_shimmer": "#eceff1",
        "theme_icons_color": "rgba(38, 50, 56, 1)",
        "theme_primary_green_50": "#e8f5e9",
        "theme_primary_green_100": "#c8e6c9",
        "theme_primary_blue_600": "#1e88e5",
        "theme_primary_blue_gray": "#eceff1",
        "theme_dark": "rgba(38, 50, 56, 1)",
        "theme_gray_005": "rgba(38, 50, 56, 0.05)",
        "theme_gray_01": "rgba(38, 50, 56, 0.1)",
        "theme_gray_02": "rgba(38, 50, 56, 0.2)",
        "theme_gray_03": "rgba(38, 50, 56, 0.3)",
        "theme_white_005": "rgba(255, 255, 255, 0.05)",
        "theme_white_012": "rgba(255, 255, 255, 0.12)",
        "theme_white": "rgba(255, 255, 255, 1)",
        "theme_black": "rgba(0, 0, 0, 1)",
        "theme_danger": "#dc5242",
        "theme_danger_hover_color": "#e4796d",
        "theme_danger_bg": "rgba(220, 82, 66, 0.5)",
        "theme_danger_bg_level_1": "rgba(220, 82, 66, 0.1)",
        "theme_danger_bg_level_2": "rgba(220, 82, 66, 0.2)",
        "theme_info": "#1e88e5",
        "theme_info_bg": "rgba(30, 136, 229, 0.1)",
        "theme_info_link": "#166dba",
        "theme_warning": "#c79d1c",
        "theme_warning_bg": "rgba(199, 157, 28, 0.2)",
        "theme_warning_link": "#9a7a16",
        "theme_success": "#6dae02",
        "theme_success_bg": "rgba(109, 174, 2, 0.1)",
        "theme_success_link": "#4d7c01",
        "theme_btn_hover_bg": "rgba(38, 50, 56, 0.05)",
        "theme_btn_active_bg": "rgba(38, 50, 56, 0.1)",
        "theme_btn_disabled_bg": "rgba(38, 50, 56, 0.05)",
        "theme_primary_btn_hover_bg": "#4caf50",
        "theme_primary_btn_active_bg": "#388e3c",
        "theme_danger_btn_bg": "#c63625",
        "theme_danger_btn_hover_bg": "#dc5242",
        "theme_danger_btn_border": "#9b2a1d",
        "theme_warning_btn_bg": "#c79d1c",
        "theme_warning_btn_hover_bg": "#e1b42b",
        "theme_warning_btn_border": "#c79d1c",
        "theme_warning_btn_hover_border": "#e1b42b",
        "theme_tab_active_bg": "rgba(67, 160, 71, 0.2)",
        "theme_tab_active_color": "#347c37",
        "theme_tag_color": "#787459",
        "theme_tag_color_hover": "#4C482E",
        "theme_tag_bg": "#FAF6D8",
        "theme_tag_bg_hover": "#F8F0C0",
        "theme_special_light_color": "#770000",
        "theme_special_light_bg": "#F0F0FF",
        "theme_find_replace_highlight_bg": "#F5D87D",
    }
    default_light = {
        "bg":       "#ffffff",
        "fg":       "#000000",
        "list_bg":  "#eaf0f7",
        "btn_bg":   "#ebe6ff",
        "log_bg":   "#dbffd9",
        "log_fg":   "#2d2d2d",
        "label":    "#475569",
        "button_text": "#1e293b",
        "accent":   "#9ab8f5",
        "accent_fill": "#9ab8f5",
        "accent_text": "#000000",
        "run_bg":   "#0cf000",
        "border":   "#000000",
        "header_bg": "#ffffff",
        "panel_bg": "#eaf0f7",
        "tab_inactive": "#657b9a",
        "glow":     "#3b82f6",
        "lore":     "#3b82f6",
        "lore_hover": "#79b4fb",
        "anach":    "#fb634d",
        "tooltip":  "#fcf34b",
        "mask_015": "rgba(0, 0, 0, 0.08)",
        "mask_025": "rgba(0, 0, 0, 0.12)",
        "mask_03":  "rgba(0, 0, 0, 0.15)",
        "mask_05":  "rgba(0, 0, 0, 0.2)",
        "mask_08":  "rgba(0, 0, 0, 0.3)",
        # Theme color channels
        "theme_backgrounds_color": "245, 247, 248",
        "theme_primaries_color": "67, 160, 71",
        "theme_blacks": "0, 0, 0",
        "theme_whites": "255, 255, 255",
        "theme_grays": "38, 50, 56",
        "theme_typeface_color": "38, 50, 56",
        "theme_cards_color": "38, 50, 56",
        # Theme colors
        "theme_level_1_bg": "#f5f7f8",
        "theme_level_2_bg": "#ffffff",
        "theme_level_3_bg": "#ffffff",
        "theme_primary": "#43a047",
        "theme_link_hover": "#5bbb60",
        "theme_border_color": "rgba(38, 50, 56, 0.1)",
        "theme_dark_border_color": "rgba(0, 0, 0, 0.12)",
        "theme_shimmer": "#eceff1",
        "theme_icons_color": "rgba(38, 50, 56, 1)",
        "theme_primary_green_50": "#e8f5e9",
        "theme_primary_green_100": "#c8e6c9",
        "theme_primary_blue_600": "#1e88e5",
        "theme_primary_blue_gray": "#eceff1",
        "theme_dark": "rgba(38, 50, 56, 1)",
        "theme_gray_005": "rgba(38, 50, 56, 0.05)",
        "theme_gray_01": "rgba(38, 50, 56, 0.1)",
        "theme_gray_02": "rgba(38, 50, 56, 0.2)",
        "theme_gray_03": "rgba(38, 50, 56, 0.3)",
        "theme_white_005": "rgba(255, 255, 255, 0.05)",
        "theme_white_012": "rgba(255, 255, 255, 0.12)",
        "theme_white": "rgba(255, 255, 255, 1)",
        "theme_black": "rgba(0, 0, 0, 1)",
        "theme_danger": "#dc5242",
        "theme_danger_hover_color": "#e4796d",
        "theme_danger_bg": "rgba(220, 82, 66, 0.5)",
        "theme_danger_bg_level_1": "rgba(220, 82, 66, 0.1)",
        "theme_danger_bg_level_2": "rgba(220, 82, 66, 0.2)",
        "theme_info": "#1e88e5",
        "theme_info_bg": "rgba(30, 136, 229, 0.1)",
        "theme_info_link": "#166dba",
        "theme_warning": "#c79d1c",
        "theme_warning_bg": "rgba(199, 157, 28, 0.2)",
        "theme_warning_link": "#9a7a16",
        "theme_success": "#6dae02",
        "theme_success_bg": "rgba(109, 174, 2, 0.1)",
        "theme_success_link": "#4d7c01",
        "theme_btn_hover_bg": "rgba(38, 50, 56, 0.05)",
        "theme_btn_active_bg": "rgba(38, 50, 56, 0.1)",
        "theme_btn_disabled_bg": "rgba(38, 50, 56, 0.05)",
        "theme_primary_btn_hover_bg": "#4caf50",
        "theme_primary_btn_active_bg": "#388e3c",
        "theme_danger_btn_bg": "#c63625",
        "theme_danger_btn_hover_bg": "#dc5242",
        "theme_danger_btn_border": "#9b2a1d",
        "theme_warning_btn_bg": "#c79d1c",
        "theme_warning_btn_hover_bg": "#e1b42b",
        "theme_warning_btn_border": "#c79d1c",
        "theme_warning_btn_hover_border": "#e1b42b",
        "theme_tab_active_bg": "rgba(67, 160, 71, 0.2)",
        "theme_tab_active_color": "#347c37",
        "theme_tag_color": "#787459",
        "theme_tag_color_hover": "#4C482E",
        "theme_tag_bg": "#FAF6D8",
        "theme_tag_bg_hover": "#F8F0C0",
        "theme_special_light_color": "#770000",
        "theme_special_light_bg": "#F0F0FF",
        "theme_find_replace_highlight_bg": "#F5D87D",
    }
    
    if dark_mode:
        # Use custom dark theme if configured
        custom = cm.user_settings.get("custom_dark_theme", {}) if hasattr(cm, 'user_settings') else {}
        if custom:
            return {**default_dark, **custom}
        return default_dark
    else:
        # Use custom light theme if configured
        custom = cm.user_settings.get("custom_light_theme", {}) if hasattr(cm, 'user_settings') else {}
        if custom:
            return {**default_light, **custom}
        return default_light

@eel.expose
def toggle_dark_mode():
    """Toggle dark mode and return new theme colors."""
    current_mode = cm.user_settings.get("dark_mode", False) if hasattr(cm, 'user_settings') else False
    new_mode = not current_mode
    cm.user_settings.setdefault("dark_mode", False)
    cm.user_settings["dark_mode"] = new_mode
    cm.save_user_settings()
    return get_theme_colors()

# =============================================================================
# SETTINGS & CONFIG
# =============================================================================
# --- CONFIG LIST MANAGEMENT (Folders, Triggers) ---
@eel.expose
def update_config_dict(dict_key, action, key, value=None):
    """Handles Dictionary-based settings (tags, presets)"""
    user_specific_keys = ["speaker_archetypes", "speaker_notes"]
    is_user_specific = dict_key in user_specific_keys
    
    if is_user_specific:
        cm.user_settings.setdefault(dict_key, {})
        target_dict = cm.user_settings
    else:
        cm.config.setdefault(dict_key, {})
        target_dict = cm.config
        
    if action == "add":
        target_dict[dict_key][key] = value
    elif action == "remove":
        if key in target_dict[dict_key]:
            del target_dict[dict_key][key]
            
    if is_user_specific:
        cm.save_user_settings()
    else:
        cm.save_all()
    return target_dict[dict_key]
    
@eel.expose
def update_config_list(list_key, action, item=None, index=None):
    """Generic handler for folders and triggers lists"""
    user_specific_keys = ["folders", "triggers"]
    is_user_specific = list_key in user_specific_keys
    
    if is_user_specific:
        cm.user_settings.setdefault(list_key, [])
        target_dict = cm.user_settings
    else:
        cm.config.setdefault(list_key, [])
        target_dict = cm.config
        
    if action == "add" and item:
        target_dict[list_key].append(item)
    elif action == "remove":
        if index is not None:
            target_dict[list_key].pop(index)
        elif item in target_dict[list_key]:
            target_dict[list_key].remove(item)
            
    if is_user_specific:
        cm.save_user_settings()
    else:
        cm.save_all()
    return target_dict[list_key]

@eel.expose
def switch_language(new_language):
    """Switch to a different language and reload config."""
    global cm, engine, _lore_engine
    success = cm.switch_language(new_language)
    if success:
        # Save language to global user_settings
        global_user_settings_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "user_settings.json")
        try:
            user_settings = {}
            if os.path.exists(global_user_settings_path):
                with open(global_user_settings_path, 'r', encoding='utf-8') as f:
                    user_settings = json.load(f)
            user_settings["language"] = new_language
            with open(global_user_settings_path, 'w', encoding='utf-8') as f:
                json.dump(user_settings, f, indent=4)
        except Exception as e:
            print(f"Error saving global user_settings: {e}")
        # Reload vocab for the new language
        reload_vocab()
        # Reinitialize engine with new config
        engine = TranslationEngine(cm.config.get("tag_map", {}))
        # Invalidate lore cache
        _lore_engine = None
    return success

@eel.expose
def create_language(language_code):
    """Create a new language directory with default config"""
    import os
    import shutil
    import json
    base_dir = os.path.dirname(os.path.abspath(__file__))
    config_dir = os.path.join(base_dir, "config", language_code)
    
    if not language_code or not language_code.isalpha() or len(language_code) != 2:
        return False, "Invalid language code (must be 2 letters)"
    
    if os.path.exists(config_dir):
        return False, "Language already exists"
    
    try:
        os.makedirs(config_dir, exist_ok=True)
        # Copy formatter_config.json from en as a template
        en_config = os.path.join(base_dir, "config", "en", "formatter_config.json")
        if os.path.exists(en_config):
            shutil.copy2(en_config, os.path.join(config_dir, "formatter_config.json"))
        # Copy archetypes.json from config/en/ as a template
        en_archetypes = os.path.join(base_dir, "config", "en", "archetypes.json")
        if os.path.exists(en_archetypes):
            shutil.copy2(en_archetypes, os.path.join(config_dir, "archetypes.json"))
        # Copy vocab files from config/en/ as templates
        en_dd1_vocab = os.path.join(base_dir, "config", "en", "dd1_vocab.json")
        if os.path.exists(en_dd1_vocab):
            shutil.copy2(en_dd1_vocab, os.path.join(config_dir, "dd1_vocab.json"))
        en_other_vocab = os.path.join(base_dir, "config", "en", "other_vocab.json")
        if os.path.exists(en_other_vocab):
            shutil.copy2(en_other_vocab, os.path.join(config_dir, "other_vocab.json"))
        
        # Copy anach_definitions.json and archaic_examples.json from config/en/ as templates
        en_anach_definitions = os.path.join(base_dir, "config", "en", "anach_definitions.json")
        if os.path.exists(en_anach_definitions):
            shutil.copy2(en_anach_definitions, os.path.join(config_dir, "anach_definitions.json"))
        en_archaic_examples = os.path.join(base_dir, "config", "en", "archaic_examples.json")
        if os.path.exists(en_archaic_examples):
            shutil.copy2(en_archaic_examples, os.path.join(config_dir, "archaic_examples.json"))
        
        # Create minimal user_settings.json with only language-specific defaults
        # Do NOT include sync settings (github_repo, github_token, sync_nickname, sync_auto)
        # Glossary is auto-located at config/<lang>/glossary.csv; bible is no longer used.
        user_settings = {
            "folders": [],
            "assets_path": "assets",
            "theme_mode": "dark",
            "dark_mode": True,
            "in_universe": True,
            "openrouter_models": [
                "openrouter/free",
                "meta-llama/llama-3.3-70b-instruct:free",
                "google/gemma-3-27b-it:free"
            ],
            "selected_openrouter_model": "openrouter/free",
            "preview_mode": True,
            "show_paid_models": False,
            "selected_preset": "Dialogue Box",
            "custom_dark_theme": {},
            "custom_light_theme": {},
            "last_stats": {
                "total": 0,
                "translated": 0,
                "percent": 0
            },
            # Sync settings intentionally omitted - must be configured per-language
        }
        with open(os.path.join(config_dir, "user_settings.json"), 'w', encoding='utf-8') as f:
            json.dump(user_settings, f, indent=4)
        
        return True, f"Created language: {language_code}"
    except Exception as e:
        return False, str(e)

@eel.expose
def get_available_languages():
    """Get list of available languages (directories in config/)"""
    import os
    config_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config")
    if not os.path.exists(config_dir):
        return ["en"]
    languages = [d for d in os.listdir(config_dir) if os.path.isdir(os.path.join(config_dir, d))]
    return sorted(languages) if languages else ["en"]

@eel.expose
def get_full_config():
    data = cm.config.copy()
    data['deepl_api_key']      = cm.get_key("deepl_api_key")
    data['openrouter_api_key'] = cm.get_key("openrouter_api_key")
    # Merge user-specific settings (includes github_token now)
    data.update(cm.user_settings)
    data['language'] = cm.language
    for key in ["folders", "triggers", "replace_rules"]:
        if key not in data:
            data[key] = []
    # Use cm.archetypes (loaded from archetypes.json) as the source of truth for
    # the Archetype tab. cm.config["archetypes"] is only seeded from lore_engine's
    # hardcoded DEFAULT_ARCHETYPES and is empty when the json holds the real data.
    data['archetypes'] = cm.archetypes.get("archetypes", {})
    return data

@eel.expose
def save_config_field(key, value):
    global _lore_engine
    print(f"[DEBUG] save_config_field: key={key}, value={value[:50] if isinstance(value, str) else value}")
    user_specific_keys = [
        "folders", "assets_path",
        "theme_mode", "dark_mode", "in_universe", "openrouter_models",
        "selected_openrouter_model", "preview_mode",
        "show_paid_models", "selected_preset", "pretranslate_openrouter_model",
        "custom_dark_theme", "custom_light_theme", "last_stats",
        "github_repo", "github_token", "sync_nickname", "sync_auto"
    ]
    if key in ["deepl_api_key", "openrouter_api_key"]:
        cm.set_key(key, value)
    elif key in user_specific_keys:
        cm.user_settings.setdefault(key, value)
        cm.user_settings[key] = value
        print(f"[DEBUG] Calling save_user_settings() for key={key}")
        cm.save_user_settings()  # Save to user_settings.json
    else:
        cm.config[key] = value
        cm.save_all()
        if key == "tag_map":
            engine.__init__(cm.config.get("tag_map", {}))
    return True

@eel.expose
def update_map_setting(section, key, value):
    if section == "tag_map" and isinstance(value, str):
        display_text = value
        # Strip ★ character (lore marker) before calculating length
        text_without_stars = display_text.replace('★', '')
        length       = engine.get_simulated_len(text_without_stars)
        cm.config.setdefault("tag_display", {})[key] = display_text
        cm.config.setdefault("tag_map",     {})[key] = length
    else:
        if section not in cm.config:
            cm.config[section] = {}
        cm.config[section][key] = value
    cm.save_all()
    if section == "tag_map":
        engine.__init__(cm.config.get("tag_map", {}))
    return True

@eel.expose
def delete_map_setting(section, key):
    if section in cm.config and key in cm.config[section]:
        del cm.config[section][key]
        if section == "tag_map":
            cm.config.get("tag_display", {}).pop(key, None)
            engine.__init__(cm.config.get("tag_map", {}))
        cm.save_all()
        return True
    return False

@eel.expose
def add_list_item(section, item):
    user_specific_keys = ["folders", "triggers"]
    is_user_specific = section in user_specific_keys
    
    if is_user_specific:
        cm.user_settings.setdefault(section, [])
        items = cm.user_settings.get(section, [])
        if item not in items:
            items.append(item)
            cm.user_settings[section] = items
            cm.save_user_settings()
    else:
        cm.config.setdefault(section, [])
        items = cm.config.get(section, [])
        if item not in items:
            items.append(item)
            cm.config[section] = items
            cm.save_all()
    return items

@eel.expose
def remove_list_item(section, item):
    user_specific_keys = ["folders", "triggers"]
    is_user_specific = section in user_specific_keys
    
    if is_user_specific:
        cm.user_settings.setdefault(section, [])
        items = cm.user_settings.get(section, [])
        if item in items:
            items.remove(item)
            cm.user_settings[section] = items
            cm.save_user_settings()
    else:
        cm.config.setdefault(section, [])
        items = cm.config.get(section, [])
        if item in items:
            items.remove(item)
            cm.config[section] = items
            cm.save_all()
    return items

@eel.expose
def update_list_item(section, index, item):
    user_specific_keys = ["folders", "triggers"]
    is_user_specific = section in user_specific_keys
    
    if is_user_specific:
        cm.user_settings.setdefault(section, [])
        items = cm.user_settings.get(section, [])
        if 0 <= index < len(items):
            items[index] = item
            cm.user_settings[section] = items
            cm.save_user_settings()
    else:
        cm.config.setdefault(section, [])
        items = cm.config.get(section, [])
        if 0 <= index < len(items):
            items[index] = item
            cm.config[section] = items
            cm.save_all()
    return items

# --- REPLACEMENT RULES ---
@eel.expose
def save_replace_rule(rule_data, index=None):
    """Saves or updates a regex replacement rule"""
    rules = cm.config.get("replace_rules", [])
    if index is not None and 0 <= index < len(rules):
        rules[index] = rule_data
    else:
        rules.append(rule_data)
    
    cm.config["replace_rules"] = rules
    cm.save_all()
    return rules

@eel.expose
def save_replace_rules(rules):
    """Saves the entire array of regex replacement rules"""
    cm.config["replace_rules"] = rules
    cm.save_all()
    return rules

@eel.expose
def save_archetype(key, name, notes):
    # MERGE into the existing record so editing name/notes in the UI keeps professions and ai_notes
    # (this used to replace the whole record with just name + notes).
    rec = dict(cm.archetypes.get("archetypes", {}).get(key) or cm.config.get("archetypes", {}).get(key) or {})
    rec.update({"name": name, "notes": notes})
    cm.config.setdefault("archetypes", {})[key] = dict(rec)
    # Keep cm.archetypes (the archetypes.json source of truth) in sync and persist it
    cm.archetypes.setdefault("archetypes", {})[key] = rec
    cm.save_archetypes()
    cm.save_all()
    return True

@eel.expose
def get_archetype_ai_notes(key):
    """Model-facing voice text for an archetype ('' if none; the prompt then falls back to the human notes)."""
    return (cm.archetypes.get("archetypes", {}).get(key, {}) or {}).get("ai_notes", "")


@eel.expose
def save_archetype_ai_notes(key, text):
    rec = cm.archetypes.setdefault("archetypes", {}).setdefault(key, {})
    if text and text.strip():
        rec["ai_notes"] = text.strip()
    else:
        rec.pop("ai_notes", None)
    cm.save_archetypes()
    cm.save_all()
    return True


# --- ARCHETYPES ---
@eel.expose
def save_archetype_data(key, data):
    """Hooks into the archetype system used by the LoreEngine"""
    if "archetypes" not in cm.config:
        cm.config["archetypes"] = {}
    
    # MERGE: a UI payload without ai_notes / professions must not erase them.
    merged = dict(cm.archetypes.get("archetypes", {}).get(key) or {})
    merged.update(data or {})
    cm.config["archetypes"][key] = dict(merged)
    # Keep cm.archetypes (the archetypes.json source of truth) in sync and persist it
    cm.archetypes.setdefault("archetypes", {})[key] = merged
    cm.save_archetypes()
    cm.save_all()
    # If LoreEngine is active, we'd trigger a reload here
    global _lore_engine
    _lore_engine = None 
    return True

# --- FILE PICKER (Parity with old filedialog) ---
@eel.expose
def pick_directory():
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    path = filedialog.askdirectory()
    root.destroy()
    return path

@eel.expose
def pick_file(title="Select File", filetypes=[("All Files", "*.*")]):
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    path = filedialog.askopenfilename(title=title, filetypes=filetypes)
    root.destroy()
    return path

@eel.expose
def add_folder(folder_path):
    """Add a folder to the watched folders list."""
    cm.user_settings.setdefault("folders", [])
    if folder_path and folder_path not in cm.user_settings["folders"]:
        cm.user_settings["folders"].append(folder_path)
        cm.save_user_settings()
        return cm.user_settings["folders"]
    return cm.user_settings.get("folders", []) if hasattr(cm, 'user_settings') else []

@eel.expose
def remove_folder(index):
    """Remove a folder from the watched folders list by index."""
    folders = cm.user_settings.get("folders", [])
    if 0 <= index < len(folders):
        folders.pop(index)
        cm.user_settings.setdefault("folders", [])
        cm.user_settings["folders"] = folders
        cm.save_user_settings()
    return folders

@eel.expose
def add_trigger(trigger_text):
    """Add a trigger to the scan triggers list."""
    cm.user_settings.setdefault("triggers", [])
    if trigger_text and trigger_text not in cm.user_settings["triggers"]:
        cm.user_settings["triggers"].append(trigger_text)
        cm.save_user_settings()
        return cm.user_settings["triggers"]
    return cm.user_settings.get("triggers", []) if hasattr(cm, 'user_settings') else []

@eel.expose
def remove_trigger(index):
    """Remove a trigger from the scan triggers list by index."""
    triggers = cm.user_settings.get("triggers", [])
    if 0 <= index < len(triggers):
        triggers.pop(index)
        cm.user_settings.setdefault("triggers", [])
        cm.user_settings["triggers"] = triggers
        cm.save_user_settings()
    return triggers

@eel.expose
def refresh_ui():
    """Refresh UI components and notify active editors."""
    global active_editors
    
    # In web context, this mainly updates the dashboard data
    # The frontend will handle the actual UI refresh
    return {
        "folders": cm.user_settings.get("folders", []),
        "triggers": cm.user_settings.get("triggers", []),
        "presets": list(cm.config.get("presets", {"Standard": 50}).keys()),
        "wall_presets": list(cm.config.get("wall_presets", {"Standard": 7}).keys()),
        "selected_preset": cm.user_settings.get("selected_preset", "Standard"),
        "wall_preset": cm.user_settings.get("wall_preset", "Standard"),
        "in_universe": cm.user_settings.get("in_universe", True),
        "preview_mode": cm.user_settings.get("preview_mode", False),
    }

@eel.expose
def notify_active_editors():
    """Notify all active editors to reload their glossary maps."""
    global active_editors
    # In web context, this would notify connected browser sessions
    # For now, return the count of active editors
    return {"active_editors": len(active_editors)}

@eel.expose
def register_editor():
    """Register a new active editor session."""
    global active_editors
    editor_id = len(active_editors)
    active_editors.append({"id": editor_id, "created": datetime.now().isoformat()})
    return {"editor_id": editor_id, "total_active": len(active_editors)}

@eel.expose
def unregister_editor(editor_id):
    """Unregister an editor session."""
    global active_editors
    active_editors = [e for e in active_editors if e.get("id") != editor_id]
    return {"active_editors": len(active_editors)}

@eel.expose
def delete_archetype(key):
    archetypes = cm.config.get("archetypes", {})
    if key in archetypes:
        del archetypes[key]
        if "archetypes" in cm.archetypes and key in cm.archetypes["archetypes"]:
            del cm.archetypes["archetypes"][key]
        cm.save_archetypes()
        cm.save_all()
        return True
    return False

@eel.expose
def reset_archetypes_to_defaults():
    try:
        from src.lore_engine import DEFAULT_ARCHETYPES
        # DEFAULT_ARCHETYPES is nested: {"archetypes": {key: {...}}}
        default_archs = DEFAULT_ARCHETYPES.get("archetypes", {})
        cm.config["archetypes"] = {k: dict(v) for k, v in default_archs.items()}
        cm.save_all()
        # Invalidate cached LoreEngine to pick up new archetypes
        global _lore_engine
        _lore_engine = None
        return cm.config["archetypes"]
    except Exception as e:
        return {"error": str(e)}

@eel.expose
def reload_archetypes_from_file():
    """Merge new archetypes from DEFAULT_ARCHETYPES into existing config."""
    try:
        from src.lore_engine import DEFAULT_ARCHETYPES
        # DEFAULT_ARCHETYPES is nested: {"archetypes": {key: {...}}}
        default_archs = DEFAULT_ARCHETYPES.get("archetypes", {})
        if "archetypes" not in cm.config:
            cm.config["archetypes"] = {}
        # Merge new archetypes without overwriting existing ones
        for key, value in default_archs.items():
            if key not in cm.config["archetypes"]:
                cm.config["archetypes"][key] = dict(value)
        cm.save_all()
        # Invalidate cached LoreEngine to pick up new archetypes
        global _lore_engine
        _lore_engine = None
        return cm.config["archetypes"]
    except Exception as e:
        return {"error": str(e)}

@eel.expose
def save_speaker_archetype(speaker, archetype_key, note=""):
    # Store in cm.config so it persists to speaker_data.json (not user_settings.json)
    cm.config.setdefault("speaker_archetypes", {})[speaker] = archetype_key if archetype_key else None
    if not archetype_key:
        cm.config["speaker_archetypes"].pop(speaker, None)
    if note:
        cm.config.setdefault("speaker_notes", {})[speaker] = note
    else:
        cm.config.setdefault("speaker_notes", {}).pop(speaker, None)
    cm.save_all()
    return True

@eel.expose
def get_archetypes_list():
    """Return list of available archetypes for dropdown."""
    archetypes = cm.archetypes.get("archetypes", {})
    result = [{"key": k, "name": v.get("name", k)} for k, v in archetypes.items()]
    result.insert(0, {"key": "", "name": "(none)"})
    return result

@eel.expose
def get_speaker_archetype(speaker):
    """Return saved archetype for a speaker."""
    debug_log("Main", f"get_speaker_archetype called for speaker: {speaker}")
    result = cm.config.get("speaker_archetypes", {}).get(speaker, "")
    debug_log("Main", f"get_speaker_archetype result: {result}")
    return result

@eel.expose
def get_speaker_note(speaker):
    """Return saved note for a speaker."""
    debug_log("Main", f"get_speaker_note called for speaker: {speaker}")
    result = cm.config.get("speaker_notes", {}).get(speaker, "")
    debug_log("Main", f"get_speaker_note result: {result}")
    return result

@eel.expose
def get_speakers_list():
    """Return list of unique speakers from current review queue."""
    speakers = set()
    for item in review_items:
        speaker = item.get("speaker", "")
        if speaker and speaker != "Unknown":
            speakers.add(speaker)
    return sorted(list(speakers))

@eel.expose
def get_entry_types_list():
    """Return list of available entry types from config."""
    rules = cm.config.get("entry_type_rules", {})
    return [{"key": k, "name": k} for k in sorted(rules.keys())]

# =============================================================================
# API HELPERS
# =============================================================================

@eel.expose
def test_deepl(key):
    target_lang = cm.config.get("deepl_target_lang", "EN-US")
    return DeepLClient(key).translate("テスト", target_lang=target_lang)

@eel.expose
def test_openrouter(key):
    return OpenRouterClient(key).chat([{"role": "user", "content": "Respond with 'Connected'"}])

@eel.expose
def fetch_models(key, free_only=True):
    models = OpenRouterClient(key).fetch_models(free_only=free_only)
    if models:
        cm.user_settings.setdefault("openrouter_models", [])
        cm.user_settings["openrouter_models"] = models
        cm.save_user_settings()
    return models

# =============================================================================
# ENGINE HELPERS
# =============================================================================

@eel.expose
def test_regex(pattern, repl, text):
    try:
        if not pattern:
            return {"text": text}
        return {"text": re.sub(pattern, repl, text)}
    except Exception as e:
        return {"error": str(e)}

@eel.expose
def get_simulated_len(text):
    text = _raw_text(text)
    if not text:
        return 0
    # Strip ★ character (lore marker) before calculating length
    text_without_stars = text.replace('★', '')
    return engine.get_simulated_len(text_without_stars)

@eel.expose
def rewrap_text(text, limit=None, entry_type=None, speaker=None, preset_name=None):
    text = _raw_text(text)
    if not text:
        return text
    if limit is None:
        limit = list(cm.config.get("presets", {"Standard": 50}).values())[0]
    try:
        entry_type_key = re.sub(r"[^a-z0-9]", "", str(entry_type or "").lower())
        presets = cm.config.get("presets", {})
        selected_preset_key = re.sub(
            r"[^a-z0-9]", "", str(preset_name or "").lower()
        )
        chat_preset = next(
            (
                name
                for name in presets
                if re.sub(r"[^a-z0-9]", "", name.lower()) == selected_preset_key
                and re.sub(r"[^a-z0-9]", "", name.lower()).startswith("chat")
            ),
            None,
        )
        if chat_preset is None and entry_type_key.startswith("chat"):
            chat_preset = next(
                (
                    name
                    for name in presets
                    if re.sub(r"[^a-z0-9]", "", name.lower()) == entry_type_key
                ),
                None,
            )
            if chat_preset is None:
                chat_preset = next(
                    (
                        name
                        for name in presets
                        if re.sub(r"[^a-z0-9]", "", name.lower()) == "chatbox"
                    ),
                    None,
                )
        if chat_preset is not None:
            subsequent_limit = int(limit) if limit is not None else int(presets[chat_preset])
            chat_preset_key = re.sub(r"[^a-z0-9]", "", chat_preset.lower())
            if chat_preset_key == "chatboxnpc" or entry_type_key == "chatboxnpc":
                speaker_name = str(speaker or "").strip()
                speaker_width = engine.get_simulated_len(speaker_name)
                timestamp_allowance = 9
                first_line_limit = max(
                    1, subsequent_limit - speaker_width - 2 - timestamp_allowance
                )
            else:
                first_line_limit = int(
                    cm.config.get("first_line_presets", {}).get(chat_preset, subsequent_limit)
                )
            return engine.master_tag_wrap(
                text, subsequent_limit, first_line_limit=first_line_limit
            )
        return engine.master_tag_wrap(text, int(limit))
    except Exception as e:
        print(f"[rewrap_text] Error: {e}")
        return text

@eel.expose
def get_tag_aware_character_count(text):
    """Get tag-aware character count for line counters."""
    text = _raw_text(text)
    if not text:
        return 0
    try:
        return engine.get_simulated_len(text)
    except Exception as e:
        print(f"[get_tag_aware_character_count] Error: {e}")
        return len(text)  # Fallback to raw length



@eel.expose
def get_standard_limit():
    selected = cm.user_settings.get("selected_preset", "Standard")
    presets  = cm.config.get("presets", {"Standard": 50})
    return presets.get(selected, list(presets.values())[0] if presets else 50)

@eel.expose
def get_wall_limit():
    selected = cm.user_settings.get("wall_preset", "Standard")
    presets  = cm.config.get("wall_presets", {"Standard": 3})
    return presets.get(selected, list(presets.values())[0] if presets else 3)

@eel.expose
def get_all_presets():
    """Return all preset values for character and line limits."""
    char_presets = cm.config.get("presets", {"Standard": 50})
    line_presets = cm.config.get("wall_presets", {"Standard": 3})
    return {
        "char_presets": char_presets,
        "line_presets": line_presets,
        "selected_char": cm.user_settings.get("selected_preset", "Standard"),
        "selected_line": cm.user_settings.get("wall_preset", "Standard"),
    }

@eel.expose
def get_preview_profiles():
    """Return complete preview metadata including hardcoded defaults."""
    pf = cm.config.get("preview_font", {})
    
    # Hardcoded defaults from formatter_config.json
    _hardcoded = {
        "dialogue": {
            "crop": [3, 5, 478, 173], "pad": 20, "fg": "#2f2b2b",
            "font_sz": 18, "line_spacing": 1, "text_x": 38, "text_y": 21,
        },
        "questlog": {
            "crop": [0, 0, 400, 107], "pad": 10, "fg": "#ffffff",
            "font_sz": 13, "line_spacing": 1, "text_x": 93, "text_y": 82,
        },
        "questlog_scroll": {
            "crop": [0, 0, 480, 335], "pad": 10, "fg": "#ffffff",
            "font_sz": 18, "line_spacing": 1, "text_x": 25, "text_y": 10,
        },
        "tutorial_body": {
            "crop": [0, 0, 480, 335], "pad": 10, "fg": "#ffffff",
            "font_sz": 18, "line_spacing": 1, "text_x": 20, "text_y": 89,
        },
        "boardquest_list": {
            "crop": [25, 129, 424, 200], "pad": 10, "fg": "#ffffff",
            "font_sz": 15, "line_spacing": 1, "text_x": 57, "text_y": 42,
        },
        "exm_list": {
            "crop": [0, 122, 435, 168], "pad": 10, "fg": "#ffffff",
            "font_sz": 18, "line_spacing": 1, "text_x": 41, "text_y": 15,
        },
        "tutorial_list": {
            "crop": [0, 0, 264, 110], "pad": 10, "fg": "#ffffff",
            "font_sz": 15, "line_spacing": 1, "text_x": 25, "text_y": 79,
        },
        "item_window": {
            "crop": [0, 124, 325, 241], "pad": 10, "fg": "#ffffff",
            "font_sz": 10, "line_spacing": 1, "text_x": 25, "text_y": 10,
        },
        "appraisal_left": {
            "crop": [0, 100, 480, 155], "pad": 10, "fg": "#ffffff",
            "font_sz": 9, "line_spacing": 1, "text_x": 45, "text_y": 36,
        },
        "appraisal_right": {
            "crop": [0, 27, 292, 70], "pad": 10, "fg": "#ffffff",
            "font_sz": 18, "line_spacing": 1, "text_x": 33, "text_y": 18,
        },
        "chat": {
            "crop": [22, 0, 366, 115], "pad": 10, "fg": "#ffffff",
            "font_sz": 18, "line_spacing": 1, "text_x": 7, "text_y": 6,
        },
        "choice": {
            "crop": [0, 0, 261, 187], "pad": 10, "fg": "#ffffff",
            "font_sz": 12, "line_spacing": 1, "text_x": 28, "text_y": 31,
        },
        "item_name": {
            "crop": [0, 0, 333, 69], "pad": 10, "fg": "#ffffff",
            "font_sz": 18, "line_spacing": 1, "text_x": 73, "text_y": 20,
        },
        "substory": {
            "crop": [2, 256, 416, 451], "pad": 10, "fg": "#2f2b2b",
            "font_sz": 18, "line_spacing": 1, "text_x": 26, "text_y": 30,
        },
    }
    
    meta = {}
    all_keys = list(_hardcoded.keys()) + [k for k in pf if k not in _hardcoded]
    for key in all_keys:
        base = dict(_hardcoded.get(key, {
            "crop": [0, 0, 200, 60], "pad": 10,
            "fg": "#000000", "font_sz": 14, "line_spacing": 1,
            "text_x": 10, "text_y": 10,
        }))
        saved = pf.get(key, {})
        if "crop"         in saved: base["crop"]         = list(saved["crop"])
        if "font_sz"      in saved: base["font_sz"]      = saved["font_sz"]
        if "line_spacing" in saved: base["line_spacing"]  = saved["line_spacing"]
        if "text_x"       in saved: base["text_x"]       = saved["text_x"]
        if "text_y"       in saved: base["text_y"]       = saved["text_y"]
        if "fg"           in saved: base["fg"]           = saved["fg"]
        meta[key] = base
    
    return meta

@eel.expose
def save_preview_profile(profile_name, profile_data):
    """Save a preview profile configuration."""
    if "preview_font" not in cm.config:
        cm.config["preview_font"] = {}
    cm.config["preview_font"][profile_name] = profile_data
    cm.save_all()
    return True

@eel.expose
def add_preview_type(profile_name):
    """Add a new preview type with default settings."""
    if "preview_font" not in cm.config:
        cm.config["preview_font"] = {}
    
    default_profile = {
        "crop": [0, 0, 200, 60],
        "pad": 10,
        "fg": "#ffffff",
        "font_sz": 14,
        "line_spacing": 1,
        "text_x": 0,
        "text_y": 0
    }
    
    cm.config["preview_font"][profile_name] = default_profile
    cm.save_all()
    return True

@eel.expose
def remove_preview_type(profile_name):
    """Remove a preview type (except built-in ones)."""
    if profile_name in ["dialogue", "choice", "questlog", "tutorial"]:
        return False  # Cannot remove built-in types
    
    if "preview_font" in cm.config and profile_name in cm.config["preview_font"]:
        del cm.config["preview_font"][profile_name]
        cm.save_all()
        return True
    return False

@eel.expose
def generate_preview_image(profile_name, text):
    """Generate a preview image with text overlay for the given profile."""
    text = _raw_text(text)
    import time
    start_time = time.time()
    try:
        import os
        import io
        import base64
        import hashlib
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        return {
            "error": f"Pillow is required for preview-image generation: {exc}",
            "debug": {"missing_module": "PIL"}
        }

    try:
        
        # Get profile data
        profiles = get_preview_profiles()
        profile = profiles.get(profile_name)
        if not profile:
            print(f"[generate_preview_image] Profile '{profile_name}' not found. Available: {list(profiles.keys())}")
            return {"error": f"Profile '{profile_name}' not found"}

        # Calibration changes affect both the rendered pixels and returned crop.
        profile_key = json.dumps(profile, sort_keys=True, separators=(",", ":"))
        cache_key = (
            f"{profile_name}:{hashlib.md5(text.encode('utf-8')).hexdigest()}:"
            f"{hashlib.md5(profile_key.encode('utf-8')).hexdigest()}"
        )

        # Check cache only after including the current profile settings.
        with _preview_cache_lock:
            if cache_key in _preview_cache:
                print(f"[generate_preview_image] Cache hit for {profile_name}")
                return _preview_cache[cache_key]

        print(f"[generate_preview_image] Cache miss for {profile_name}, text={text[:50]}...")
        cache_check_time = time.time()
        
        print(f"[generate_preview_image] Profile found: {profile}")
        print(f"[generate_preview_image] Text parameters - font_sz: {profile.get('font_sz', 14)}, line_spacing: {profile.get('line_spacing', 1)}, text_x: {profile.get('text_x', 10)}, text_y: {profile.get('text_y', 10)}")
        print(f"[generate_preview_image] Received text has {text.count(chr(10))} newlines, {len(text)} chars")
        print(f"[generate_preview_image] First 200 chars: {text[:200]}")
        profile_time = time.time()
        image_load_time = profile_time  # Default if no image loaded
        
        # Load actual PNG image from assets
        # assets_path is in user_settings, not the main config
        assets_path = cm.user_settings.get("assets_path") if hasattr(cm, 'user_settings') else None
        if not assets_path:
            return {
                "error": "Assets path not configured",
                "debug": {
                    "has_user_settings": hasattr(cm, 'user_settings'),
                    "assets_path": assets_path
                }
            }
        
        # Don't crop in Python - return full image and use CSS to position based on crop values
        # This prevents zooming when crop dimensions change
        # Try to load actual PNG files
        src_candidates = [
            os.path.join(assets_path, f"{profile_name}_box.png"),
            os.path.join(assets_path, "dialogue_box.png"),
            os.path.join(assets_path, "choice_box.png"),
            os.path.join(assets_path, "questlog_box.png"),
            os.path.join(assets_path, "tutorial_box.png"),
        ]
        
        final_base = None
        for png_path in src_candidates:
            print(f"[generate_preview_image] Trying to load: {png_path}, exists: {os.path.exists(png_path)}")
            if not os.path.exists(png_path):
                continue
            try:
                with Image.open(png_path) as img:
                    final_base = img.convert("RGBA")
                print(f"[generate_preview_image] Successfully loaded: {png_path}")
                image_load_time = time.time()
                break
            except Exception as e:
                print(f"[generate_preview_image] Failed to load {png_path}: {e}")
                continue
        
        # Fallback to procedural if no image found - create with transparency
        if final_base is None:
            print(f"[generate_preview_image] No PNG found, using procedural fallback")
            _box_styles = {
                "dialogue": {"bg": (242, 238, 220, 255), "border": (180, 160, 100, 255)},
                "choice":   {"bg": (30, 25, 45, 255),    "border": (120, 100, 200, 255)},
                "questlog": {"bg": (45, 45, 55, 255),    "border": (100, 100, 120, 255)},
                "tutorial": {"bg": (35, 55, 35, 255),    "border": (100, 150, 100, 255)},
            }
            style = _box_styles.get(profile_name, {"bg": (40, 40, 40, 255), "border": (100, 100, 100, 255)})
            # Use fixed size for fallback - don't use crop dimensions
            final_base = Image.new('RGBA', (800, 300), style["bg"])
            draw = ImageDraw.Draw(final_base)
            border_color = style["border"]
            draw.rectangle([0, 0, 799, 299], outline=border_color, width=2)
        
        # Try to load font
        font_path = os.path.join(assets_path, "DDONfont.otf")
        print(f"[generate_preview_image] Font path: {font_path}, exists: {os.path.exists(font_path)}")
        if not os.path.exists(font_path):
            font_path = None
        
        font_load_time = time.time()
        if not font_path:
            # Fallback to system font
            print(f"[generate_preview_image] Font not found, using system font")
            try:
                font = ImageFont.truetype("arial.ttf", profile.get("font_sz", 14))
            except Exception as e:
                print(f"[generate_preview_image] System font failed: {e}, using default")
                font = ImageFont.load_default()
        else:
            try:
                font = ImageFont.truetype(font_path, profile.get("font_sz", 14))
                print(f"[generate_preview_image] Successfully loaded custom font")
            except Exception as e:
                print(f"[generate_preview_image] Custom font failed: {e}, using default")
                font = ImageFont.load_default()
        
        # Add text overlay on RGBA image
        draw = ImageDraw.Draw(final_base)
        text_x = profile.get("text_x", 10)
        text_y = profile.get("text_y", 10)
        
        # Get crop values to pass to JavaScript for positioning
        crop = profile.get("crop", [0, 0, 0, 0])
        text_color = profile.get("fg", "#ffffff")
        
        # Convert hex color to RGBA (with full opacity)
        if text_color.startswith("#"):
            text_color = tuple(int(text_color[i:i+2], 16) for i in (1, 3, 5)) + (255,)
        elif isinstance(text_color, str):
            text_color = (255, 255, 255, 255)  # Default white with full opacity
        
        # Draw text with boundary checking only (no automatic wrapping)
        line_spacing = profile.get("line_spacing", 1)
        if line_spacing <= 1:
            line_spacing = 1.2
        
        # Get image dimensions for boundary checking
        img_width, img_height = final_base.size
        margin = 10  # Safety margin from edges
        
        # Crop values use absolute image coordinates, as does text_y.
        crop = profile.get("crop", [0, 0, img_width, img_height])
        max_text_bottom = crop[3] - margin if crop[3] > 0 else img_height - margin
        
        # Split text by manual newlines only (no automatic wrapping)
        lines = text.split('\n')
        y_offset = text_y
        font_size = profile.get("font_sz", 14)
        
        for line in lines:
            if y_offset + font_size > max_text_bottom:
                # Stop if we've reached the bottom boundary
                print(f"[generate_preview_image] Text truncated - reached bottom boundary at y={y_offset}")
                break
                
            if line.strip():
                draw.text((text_x, y_offset), line, fill=text_color, font=font)
            
            y_offset += int(font_size * line_spacing)
        
        text_draw_time = time.time()
        
        # Convert to base64 (preserve RGBA/transparency)
        buffer = io.BytesIO()
        final_base.save(buffer, format='PNG')
        img_base64 = base64.b64encode(buffer.getvalue()).decode()
        
        print(f"[generate_preview_image] Successfully generated preview: {final_base.width}x{final_base.height}")
        print(f"[generate_preview_image] Base64 size: {len(img_base64)} bytes")
        print(f"[generate_preview_image] Timing - Cache check: {(cache_check_time - start_time)*1000:.2f}ms, Profile: {(profile_time - cache_check_time)*1000:.2f}ms, Image load: {(image_load_time - profile_time)*1000:.2f}ms, Font load: {(font_load_time - image_load_time)*1000:.2f}ms, Text draw: {(text_draw_time - font_load_time)*1000:.2f}ms, Base64: {(time.time() - text_draw_time)*1000:.2f}ms, Total: {(time.time() - start_time)*1000:.2f}ms")
        
        result = {
            "image": f"data:image/png;base64,{img_base64}",
            "width": final_base.width,
            "height": final_base.height,
            "crop": crop
        }
        
        # Store in cache
        with _preview_cache_lock:
            _preview_cache[cache_key] = result
            # Limit cache size to 100 entries
            if len(_preview_cache) > 100:
                # Remove oldest entry (first key)
                _preview_cache.pop(next(iter(_preview_cache)))
        
        return result
        
    except Exception as e:
        import traceback
        print(f"[generate_preview_image] Exception: {e}")
        traceback.print_exc()
        return {"error": f"Failed to generate preview: {str(e)}"}

# --- GLOSSING / WORD LOOKUP ---

# --- LORE CONTEXT CACHE ---
_lore_context_cache = {}
_lore_context_cache_lock = threading.Lock()

def _reload_glossary_caches():
    """Reload glossary-derived caches after the glossary file changed on disk.

    A GitHub pull (or manual pull) can update config/<lang>/glossary.csv without
    going through save_reference_entry, so the in-memory LoreEngine and the
    persisted prefetch/lore caches would otherwise keep showing stale data
    (e.g. a multi-option meaning rendered as a single entry). This forces a
    fresh load and clears every cache that depends on the glossary.
    """
    try:
        global _lore_engine, _gloss_engine, _gloss_engine_last_lore_map
        # Force the LoreEngine to re-read the glossary from disk.
        le = _get_lore_engine()
        if le is not None:
            le.load_data("", _get_glossary_path())
        # Clear the per-line lore context cache (keyed by JP text).
        with _lore_context_cache_lock:
            _lore_context_cache.clear()
        # Clear the persisted prefetch cache (keyed by category::idx) so the
        # References panel re-renders with the new glossary data.
        if '_prefetch_mgr' in globals() and _prefetch_mgr is not None:
            try:
                _prefetch_mgr.clear_cache()
            except Exception:
                pass
        # Clear the gloss cache so GlossEngine picks up the new lore_map.
        with _gloss_cache_lock:
            _gloss_cache.clear()
        _gloss_engine_last_lore_map = None  # force GlossEngine to rebuild
        print("[_reload_glossary_caches] Reloaded glossary and cleared dependent caches")
    except Exception as e:
        print(f"[_reload_glossary_caches] Error: {e}")

# Reload glossary-derived caches only when a pull actually changes a
# glossary-affecting file (glossary.csv / archetypes.json). sync_pull invokes
# this hook in that case; unchanged pulls do NOT trigger it, so the prefetch
# cache is preserved instead of being wiped and recomputed for every entry.
# Registered here (after the function is defined) to avoid a forward-reference
# NameError at module load time.
github_sync.set_glossary_reload_hook(_reload_glossary_caches)

def _has_usable_gloss(tokens):
    """Return True only when a cached gloss contains a real candidate."""
    if not isinstance(tokens, list):
        return False
    for token in tokens:
        if not isinstance(token, dict):
            continue
        for candidate in token.get("candidates") or []:
            value = str(candidate).strip()
            if value and value not in {"[", "]"}:
                return True
    return False
@eel.expose
def get_gloss(jp_text):
    """Returns morpheme gloss for the given JP text via GlossEngine."""
    jp_text = _raw_text(jp_text)
    print(f"[get_gloss] Called with: {jp_text[:50] if jp_text else 'None'}...")
    if not jp_text:
        return []
    
    # Check prefetch cache first (in-memory, fastest)
    global _prefetch_mgr
    if _prefetch_mgr:
        # Try to find cached gloss by matching jp_text in cached items
        with _prefetch_mgr._lock:
            for cache_key, cached_data in _prefetch_mgr._cache.items():
                # Check if this cached entry has gloss data
                if cached_data.get('gloss_result'):
                    # We can't easily match by jp_text since prefetch caches by category::idx
                    # Skip for now - would need to pass category/idx to use this cache
                    pass
    
    # Check ConfigManager cache (file-based, per-language)
    cached = cm.get_cached("gloss", jp_text)
    if _has_usable_gloss(cached):
        print(f"[get_gloss] Cache hit for: {jp_text[:30]}...")
        return cached
    
    ge = _get_gloss_engine()
    print(f"[get_gloss] GlossEngine: {ge}")
    if not ge:
        return []
    # Debug: show lore_map keys from LoreEngine (not cm.config)
    le = _get_lore_engine()
    lore_map = le.lore_map if le else {}
    print(f"[get_gloss] LoreEngine lore_map has {len(lore_map)} keys")
    if "メガド" in lore_map:
        print(f"[get_gloss] Found メガド in lore_map: {lore_map['メガド']}")
    
    # Run gloss with timeout wrapper
    import time
    import re
    start = time.time()
    print(f"[get_gloss] Starting gloss() call with 10s timeout")
    
    # Strip tags from text before sending to gloss engine
    tag_map = cm.config.get("tag_map", {})
    original_text = jp_text
    for tag_key in tag_map.keys():
        tag_pattern = f"<{tag_key}>"
        jp_text = jp_text.replace(tag_pattern, "")
    # Also strip common control tags
    jp_text = re.sub(r'<[^>]+>', '', jp_text)
    
    print(f"[get_gloss] Text length: {len(original_text)} -> {len(jp_text)} chars after stripping tags")
    print(f"[get_gloss] First 100 chars: {jp_text[:100]}")
    
    # Batch process gloss for text longer than 200 chars
    if len(jp_text) > 200:
        print(f"[get_gloss] Text longer than 200 chars, processing in batches")
        # Split text into chunks of ~150 chars
        chunk_size = 150
        chunks = []
        for i in range(0, len(jp_text), chunk_size):
            chunk = jp_text[i:i+chunk_size]
            chunks.append(chunk)
        
        print(f"[get_gloss] Split into {len(chunks)} chunks")
        all_results = []
        
        for i, chunk in enumerate(chunks):
            print(f"[get_gloss] Processing chunk {i+1}/{len(chunks)} ({len(chunk)} chars)")
            try:
                tokens = ge.gloss(chunk)
                # Convert tokens to serializable dicts (minimize payload for Eel speed)
                result = [
                    {
                        "surface": t.surface,
                        "pos": t.pos,
                        "candidates": t.candidates[:5] if t.candidates else [],  # Limit to top 5 candidates
                        "is_lore": t.is_lore,
                    }
                    for t in tokens
                ]
                all_results.extend(result)
                print(f"[get_gloss] Chunk {i+1} completed, got {len(result)} tokens")
            except Exception as e:
                print(f"[get_gloss] Error processing chunk {i+1}: {e}")
        
        print(f"[get_gloss] Batch processing completed, total {len(all_results)} tokens")
        # Cache result using ConfigManager (file-based, per-language)
        cm.set_cached("gloss", jp_text, all_results)
        print(f"[get_gloss] Returning {len(all_results)} dicts, total time: {(time.time() - start)*1000:.0f}ms")
        return all_results
    
    def _gloss_with_timeout():
        try:
            tokens = ge.gloss(jp_text)
            print(f"[get_gloss] gloss() returned, got {len(tokens) if tokens else 'None'} tokens")
            # Convert tokens to serializable dicts (minimize payload for Eel speed)
            result = [
                {
                    "surface": t.surface,
                    "pos": t.pos,
                    "candidates": t.candidates[:5] if t.candidates else [],  # Limit to top 5 candidates
                    "is_lore": t.is_lore,
                }
                for t in tokens
            ]
            print(f"[get_gloss] Converted {len(result)} tokens to dicts")
            # Cache result using ConfigManager (file-based, per-language)
            cm.set_cached("gloss", jp_text, result)
            return result
        except Exception as e:
            print(f"[get_gloss] Error: {e}")
            import traceback
            traceback.print_exc()
            return None
    
    # Run gloss in thread with timeout
    result_container = [None]
    def _run():
        result_container[0] = _gloss_with_timeout()
    
    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    thread.join(timeout=5.0)  # 5 second timeout for gloss() - fail fast for UI responsiveness
    
    if thread.is_alive():
        print(f"[get_gloss] Timeout after 5s, returning empty result")
        return []
    
    if result_container[0]:
        print(f"[get_gloss] Returning {len(result_container[0])} dicts, total time: {(time.time() - start)*1000:.0f}ms")
        return result_container[0]
    
    print(f"[get_gloss] No result, returning empty")
    return []

@eel.expose
def save_reference_entry(term, meaning, description='', existing_term=None, glossary_path=None):
    """Create or edit a glossary/reference entry in the configured glossary CSV."""
    try:
        if not glossary_path:
            glossary_path = _get_glossary_path()
        if not glossary_path:
            raise ValueError('No glossary path configured')

        os.makedirs(os.path.dirname(glossary_path), exist_ok=True)
        save_reference_entry_to_csv(glossary_path, term, meaning, description=description, existing_term=existing_term)
        le = _get_lore_engine()
        if le:
            le.load_data("", glossary_path)
        # Invalidate caches so the References panel re-renders fresh glossary data
        # (otherwise it shows the pre-edit cached result for the current line).
        # Targeted: only drop the per-line lore context and the prefetch entries
        # whose source text actually contains the changed term, instead of
        # wiping the entire cache and forcing every entry to re-run.
        with _lore_context_cache_lock:
            _lore_context_cache.clear()
        if '_prefetch_mgr' in globals() and _prefetch_mgr is not None:
            try:
                _prefetch_mgr.invalidate_by_term(term)
            except Exception:
                pass
        # Upload the glossary change to GitHub. Glossary edits don't otherwise
        # fire a push, so request one here (urgent: 1 min). The push compares a
        # content hash, so a smaller-but-different file still uploads.
        try:
            if not _sync_blocked():
                github_sync.request_push(urgent=True)
        except Exception as e:
            print(f"[save_reference_entry] Push request failed: {e}")
        return {'ok': True, 'path': glossary_path}
    except Exception as e:
        print(f"[save_reference_entry] Error: {e}")
        return {'ok': False, 'error': str(e)}

@eel.expose
def get_reference_entry(term, glossary_path=None):
    """Read an existing glossary/reference row (including description) by term."""
    try:
        import csv as _csv
        if not glossary_path:
            glossary_path = _get_glossary_path()
        if not glossary_path or not os.path.exists(glossary_path):
            return {'ok': False, 'error': 'No glossary path configured'}
        term = (term or '').strip()
        if not term:
            return {'ok': False, 'error': 'Term required'}
        with open(glossary_path, 'r', encoding='utf-8-sig', newline='') as fh:
            reader = _csv.reader(fh)
            for row in reader:
                if row and row[0].strip() == term:
                    meaning = row[1].strip() if len(row) > 1 else ''
                    description = row[5].strip() if len(row) > 5 else ''
                    return {'ok': True, 'term': row[0].strip(), 'meaning': meaning, 'description': description}
        return {'ok': False, 'error': 'Reference not found'}
    except Exception as e:
        print(f"[get_reference_entry] Error: {e}")
        return {'ok': False, 'error': str(e)}

@eel.expose
def delete_reference_entry(term, glossary_path=None):
    """Delete a glossary/reference entry by term and upload the change to GitHub."""
    try:
        if not glossary_path:
            glossary_path = _get_glossary_path()
        if not glossary_path:
            raise ValueError('No glossary path configured')

        from src.lore_engine import delete_reference_entry_from_csv
        deleted = delete_reference_entry_from_csv(glossary_path, term)
        if not deleted:
            return {'ok': False, 'error': 'Reference not found'}

        le = _get_lore_engine()
        if le:
            le.load_data("", glossary_path)
        # Invalidate caches so the References panel re-renders without the term
        with _lore_context_cache_lock:
            _lore_context_cache.clear()
        if '_prefetch_mgr' in globals() and _prefetch_mgr is not None:
            try:
                _prefetch_mgr.invalidate_by_term(term)
            except Exception:
                pass
        # Upload the now-smaller glossary.csv to GitHub. The push compares a
        # content hash (not file size), so a smaller-but-different file still
        # uploads. Glossary edits don't otherwise fire a push, so do it here.
        try:
            if not _sync_blocked():
                github_sync.request_push(urgent=True)
        except Exception as e:
            print(f"[delete_reference_entry] Push request failed: {e}")
        return {'ok': True, 'path': glossary_path}
    except Exception as e:
        print(f"[delete_reference_entry] Error: {e}")
        return {'ok': False, 'error': str(e)}

@eel.expose
def get_lore_context(jp_text):
    """Returns lore glossary + tag display matches for the given JP text."""
    jp_text = _raw_text(jp_text)
    if not jp_text:
        return []
    
    # Check cache
    with _lore_context_cache_lock:
        if jp_text in _lore_context_cache:
            return _lore_context_cache[jp_text]
    
    # Run lore context in a thread to avoid blocking Eel event loop
    result_container = [None]
    error_container = [None]
    
    def _run_lore_context():
        try:
            import time
            start = time.time()
            print(f"[get_lore_context] Starting lore context lookup")
            le = _get_lore_engine()
            if not le:
                error_container[0] = "LoreEngine not available"
                return
            result = []
            # Lore glossary matches
            lore_start = time.time()
            for jp, en in le.scan_text(jp_text):
                result.append({"jp": jp, "en": en, "is_lore": True})
            lore_time = time.time() - lore_start
            print(f"[get_lore_context] lore scan completed in {lore_time*1000:.0f}ms, found {len(result)} matches")
            # Tag display matches
            tag_start = time.time()
            tag_map = cm.config.get("tag_map", {})
            tag_display = cm.config.get("tag_display", {})
            for tag_key in tag_map.keys():
                tag_pattern = f"<{tag_key}>"
                if tag_pattern in jp_text:
                    display_text = tag_display.get(tag_key, tag_key)
                    result.append({"jp": f"<{tag_key}>", "en": display_text, "is_lore": False})
            tag_time = time.time() - tag_start
            print(f"[get_lore_context] tag scan completed in {tag_time*1000:.0f}ms")
            # Cache result
            with _lore_context_cache_lock:
                _lore_context_cache[jp_text] = result
            result_container[0] = result
            print(f"[get_lore_context] Total time: {(time.time() - start)*1000:.0f}ms")
        except Exception as e:
            print(f"[get_lore_context] Error: {e}")
            error_container[0] = str(e)
    
    thread = threading.Thread(target=_run_lore_context)
    thread.start()
    thread.join(timeout=30.0)  # Wait up to 30 seconds for the thread to complete
    
    if error_container[0]:
        print(f"[get_lore_context] Error: {error_container[0]}")
        return []
    if result_container[0] is not None:
        return result_container[0]
    
    # If thread didn't complete in time, return empty result but log it
    print(f"[get_lore_context] Timeout after 30s - returning empty result")
    return []

@eel.expose
def scan_anachronisms(en_text):
    """Scan English text for modern words that should use archaic alternatives."""
    en_text = _raw_text(en_text)
    if not en_text:
        return []
    
    # Check ConfigManager cache (file-based, per-language)
    cached = cm.get_cached("anachronisms", en_text)
    if cached:
        print(f"[scan_anachronisms] Cache hit")
        return cached
    
    try:
        le = _get_lore_engine()
        if not le:
            return []
        result = le.scan_anachronisms(en_text)
        # Cache result using ConfigManager (file-based, per-language)
        cm.set_cached("anachronisms", en_text, result)
        return result
    except Exception as e:
        print(f"[scan_anachronisms] Error: {e}")
        return []

def _normalize_definition_result(result):
    """Return [definition, example] for the frontend."""
    if result is None:
        return ["", ""]
    if isinstance(result, str):
        return [result, ""]
    if isinstance(result, (list, tuple)):
        defn = result[0] if len(result) > 0 else ""
        example = result[1] if len(result) > 1 else ""
        return [defn or "", example or ""]
    return ["", ""]

@eel.expose
def get_definition(word, is_dd1=None):
    """Return cached definition for word, or fetch it from local examples.
    `is_dd1` (bool|None): when provided, restricts the lookup to the matching
    definition section so a word present in both dd1 and other vocab resolves to
    the definition matching its actual source."""
    if not word:
        return ["", ""]
    try:
        le = _get_lore_engine()
        if not le:
            return ["", ""]
        sync_result = le.get_definition(word, is_dd1=is_dd1)
        if sync_result is not None:
            return _normalize_definition_result(sync_result)
        result_container = [None]
        def _callback(w, defn):
            result_container[0] = defn
        le.get_definition(word, _callback, is_dd1=is_dd1)
        import time
        for _ in range(10):
            if result_container[0] is not None:
                return _normalize_definition_result(result_container[0])
            time.sleep(0.1)
        return _normalize_definition_result(le.get_definition(word, is_dd1=is_dd1))
    except Exception as e:
        print(f"[get_definition] Error: {e}")
        return ["", ""]

@eel.expose
def prefetch_definitions(words):
    """Background-fetch definitions for a list of words, populating the cache."""
    if not words:
        return {"status": "ok", "message": "No words to prefetch"}
    try:
        le = _get_lore_engine()
        if not le:
            return {"status": "error", "message": "LoreEngine not available"}
        le.prefetch_definitions(words)
        return {"status": "ok", "message": f"Prefetching {len(words)} words"}
    except Exception as e:
        print(f"[prefetch_definitions] Error: {e}")
        return {"status": "error", "message": str(e)}

@eel.expose
def get_adjacent_context(path, row_idx):
    """Returns prev/next rows (0-based row_idx into the CSV rows list)."""
    print(f"[get_adjacent_context] Called with path={path}, row_idx={row_idx}")
    if not path or row_idx is None:
        print(f"[get_adjacent_context] Returning empty: path={path}, row_idx={row_idx}")
        return {}
    try:
        _, _, rows = _read_csv_cached(path)
        print(f"[get_adjacent_context] Read {len(rows)} rows from CSV")
        
        # Row index is used directly (no header row in source CSVs)
        data_row_idx = row_idx
        
        result = {}
        if data_row_idx > 0:
            prev = rows[data_row_idx - 1]
            result["prev"] = {
                "jp": (prev[CSV_COL_JP] if len(prev) > CSV_COL_JP else "").replace("\r", ""),
                "en": (prev[CSV_COL_EN] if len(prev) > CSV_COL_EN else "").replace("\r", ""),
            }
            print(f"[get_adjacent_context] Found prev row at index {data_row_idx - 1}")
        if data_row_idx < len(rows) - 1:
            nxt = rows[data_row_idx + 1]
            result["next"] = {
                "jp": (nxt[CSV_COL_JP] if len(nxt) > CSV_COL_JP else "").replace("\r", ""),
                "en": (nxt[CSV_COL_EN] if len(nxt) > CSV_COL_EN else "").replace("\r", ""),
            }
            print(f"[get_adjacent_context] Found next row at index {data_row_idx + 1}")
        # print(f"[get_adjacent_context] Returning result: {result}")  # Disabled due to encoding issues
        return result
    except Exception as e:
        print(f"[get_adjacent_context] Error: {e}")
        import traceback
        traceback.print_exc()
        return {}

@eel.expose
def get_archetype_options():
    archetypes = cm.config.get("archetypes", {})
    return [
        {"key": k, "name": v.get("name", k), "notes": v.get("notes", "")}
        for k, v in archetypes.items()
    ]

@eel.expose
def get_archetype_notes(archetype_key):
    """Return notes for a specific archetype."""
    if not archetype_key:
        return ""
    # Read from cm.archetypes (loaded from archetypes.json), NOT cm.config
    # ["archetypes"] — the latter is only seeded from lore_engine's hardcoded
    # DEFAULT_ARCHETYPES and is empty when archetypes.json holds the real data,
    # which made the notes panel and Archetype tab show nothing.
    archetypes = cm.archetypes.get("archetypes", {})
    return archetypes.get(archetype_key, {}).get("notes", "")

# =============================================================================
# BATCH RUNNER
# =============================================================================

def _scan_rows_by_trigger(folders, triggers):
    """Return every CSV row (translated or not) whose joined cells contain a
    trigger string. Used to load trigger-matched entries into the editor queue
    after a batch scan, so the user can actually see/work the matched lines —
    not just the ones that have 'issues'."""
    import csv as _csv
    matched = []
    seen = set()
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for root, _dirs, files in os.walk(folder):
            for name in files:
                if not name.endswith(".csv"):
                    continue
                f_path = os.path.join(root, name)
                try:
                    _raw, _dialect, rows = _read_csv_cached(f_path)
                except Exception as e:
                    print(f"[_scan_rows_by_trigger] Failed to read {f_path}: {e}")
                    continue
                for r_idx, row in enumerate(rows):
                    if len(row) <= 3:
                        continue
                    if not row_matches_triggers(row, triggers):
                        continue
                    jp_text = row[CSV_COL_JP] if len(row) > CSV_COL_JP else ""
                    if not jp_text:
                        continue
                    item_id = f"{os.path.relpath(f_path, folder)}::{r_idx}"
                    if item_id in seen:
                        continue
                    seen.add(item_id)
                    matched.append({
                        "id": item_id,
                        "jp": jp_text,
                        "en": row[CSV_COL_EN].strip() if len(row) > CSV_COL_EN else "",
                        "speaker": row[CSV_COL_SPEAKER].strip() if len(row) > CSV_COL_SPEAKER else "Unknown",
                        "entry_type": row[CSV_COL_ENTRY_TYPE].strip() if len(row) > CSV_COL_ENTRY_TYPE else "MANUAL",
                        "file_path": f_path,
                        "row_idx": r_idx,
                    })
    return matched


@eel.expose
def start_batch_scan(preset_name="Standard", wall_preset_name="Standard"):
    global review_items, current_review_idx, batch_scan_complete
    for q in review_queues.values():
        q.clear()
    # Clear the manual translation queue too — a batch scan is a fresh context
    # and should not carry over stale items from a previous manual load.
    review_items = []
    _save_review_items()
    current_review_idx = 0
    batch_scan_complete = False

    # Save selected limits and UI state
    cm.user_settings.setdefault("selected_preset", preset_name)
    cm.user_settings["selected_preset"] = preset_name
    cm.user_settings.setdefault("wall_preset", wall_preset_name)
    cm.user_settings["wall_preset"]     = wall_preset_name
    cm.user_settings.setdefault("in_universe", True)
    cm.user_settings["in_universe"]     = cm.user_settings.get("in_universe",  True)
    cm.save_user_settings()

    limit      = cm.config.get("presets",      {}).get(preset_name, 50)
    wall_limit = cm.config.get("wall_presets", {}).get(wall_preset_name, 7)

    settings = BatchSettings(
        limit            = limit,
        wall_limit       = wall_limit,
        triggers         = cm.user_settings.get("triggers",     []) if hasattr(cm, 'user_settings') else [],
        do_in_universe   = cm.user_settings.get("in_universe",  True) if hasattr(cm, 'user_settings') else True,
        folders          = cm.user_settings.get("folders",      []) if hasattr(cm, 'user_settings') else [],
        tag_map          = cm.config.get("tag_map",      {}),
        entry_type_rules = cm.config.get("entry_type_rules", {}),
        replace_rules    = cm.config.get("replace_rules",    []),
        preview_mode     = cm.user_settings.get("preview_mode",     False) if hasattr(cm, 'user_settings') else False,
        checkpoint_file  = os.path.join(os.path.dirname(os.path.abspath(__file__)), "batch_checkpoint.json"),
    )

    def log_cb(msg):   eel.log_to_js(msg)
    def prog_cb(pct):  eel.update_progress(pct)

    def done_cb(limit, wall_limit):
        global review_items, batch_scan_complete
        # Save queues to disk for persistence
        _save_review_queues()
        # If triggers are set, load the matched rows into the editor queue so the
        # user can actually see/work the entries (not just the issue-queue ones).
        _triggers = settings.triggers
        _folders = settings.folders
        if _triggers and _folders:
            matched = _scan_rows_by_trigger(_folders, _triggers)
            review_items = []
            current_review_idx = 0
            for m in matched:
                review_items.append({
                    "id": m["id"],
                    "speaker": m["speaker"] or "Unknown",
                    "jp": m["jp"],
                    "en": m["en"],
                    "category": m["entry_type"] or "MANUAL",
                    "entry_type": m["entry_type"] or "MANUAL",
                    "path": m["file_path"],
                    "row": m["row_idx"],
                })
            _save_review_items()
            cm.user_settings["review_items_source"] = "trigger_scan"
            cm.save_user_settings()
            print(f"[done_cb] Loaded {len(review_items)} trigger-matched rows into editor queue")
        print(f"[done_cb] Scan complete, saved {sum(len(q) for q in review_queues.values())} issue items")
        # Set completion flag LAST, after review_items is fully populated, so the
        # UI poll never reads an empty queue in the window before population.
        batch_scan_complete = True

    threading.Thread(
        target=run_batch,
        args=(settings, cm, engine, review_queues, log_cb, prog_cb, done_cb),
        daemon=True,
    ).start()
    return True

# =============================================================================
# REVIEWER
# =============================================================================

@eel.expose
def is_batch_scan_complete():
    """Check if the batch scan has completed."""
    global batch_scan_complete
    return batch_scan_complete

@eel.expose
def get_queue_structure():
    """Return the queue structure with categories (matching old EditorWindow)."""
    categories = {
        "Tag Issues (Complex Tags)": "tag",
        "Line Limit": "wall",
        "Double Dashes": "dash",
        "Possible Anachronisms": "anach",
    }
    result = {
        "Manual Translation": {
            "queue_key": "manual",
            "texts": [],
            "count": len(review_items),
        }
    }
    for display_name, queue_key in categories.items():
        queue_data = review_queues.get(queue_key, {})
        result[display_name] = {
            "queue_key": queue_key,
            "texts": list(queue_data.keys()),
            "count": len(queue_data),
        }
    return result

@eel.expose
def get_items_for_category(category_display_name):
    """Return items for a specific category (for string list)."""
    categories = {
        "Tag Issues (Complex Tags)": "tag",
        "Line Limit": "wall",
        "Double Dashes": "dash",
        "Possible Anachronisms": "anach",
    }
    queue_key = categories.get(category_display_name)
    if not queue_key:
        return []
    
    queue_data = review_queues.get(queue_key, {})
    items = []
    for orig_text, instances in queue_data.items():
        inst = instances[0]
        # Read CSV to get Japanese source at row[2]
        jp_source = orig_text  # Default to orig_text if CSV read fails
        try:
            _, _, rows = _read_csv_cached(inst["path"])
            if inst["row_idx"] < len(rows):
                row = rows[inst["row_idx"]]
                if len(row) > CSV_COL_JP:
                    jp_source = row[CSV_COL_JP]
        except Exception as e:
            print(f"[get_items_for_category] Error reading CSV: {e}")
        
        items.append({
            "id": f"{inst['path']}::{inst['row_idx']}",
            "speaker": inst.get("speaker", "Unknown"),
            "jp": jp_source,
            "en": orig_text,
            "category": queue_key.upper(),  # Add category for entry type display
            "path": inst["path"],
            "row": inst["row_idx"],
            "entry_type": inst.get("entry_type", ""),
        })
    return items

@eel.expose
def get_all_items_in_queue():
    """Return the full flat review queue for the Reviewer tab.

    Manual-translation items store the entry type in the ``category`` field (not
    ``entry_type``), so populate ``entry_type`` from ``category`` when it is missing.
    """
    items = []
    for it in review_items:
        entry = dict(it)
        if not entry.get("entry_type") and entry.get("category"):
            entry["entry_type"] = entry["category"]
        items.append(entry)
    return items


@eel.expose
def get_row_text(path, row_idx):
    """Return (jp,en,speaker,entry_type) from a CSV row.

    This is used by the frontend to refresh stale cached queue items. If the user
    loaded a queue from localStorage (or an older cache file) when CSV parsing
    was incorrect, fields may appear truncated. Re-reading from disk ensures the
    editor reflects the current CSV contents.
    """
    try:
        if not path or row_idx is None:
            return None
        row_idx = int(row_idx)
        if row_idx < 0:
            return None
        _, _, rows = _read_csv_cached(path)
        if row_idx >= len(rows):
            return None
        row = rows[row_idx]
        jp = row[CSV_COL_JP] if len(row) > CSV_COL_JP else ""
        en = row[CSV_COL_EN] if len(row) > CSV_COL_EN else ""
        speaker = row[CSV_COL_SPEAKER].strip() if len(row) > CSV_COL_SPEAKER and row[CSV_COL_SPEAKER] else ""
        entry_type = row[CSV_COL_ENTRY_TYPE].strip() if len(row) > CSV_COL_ENTRY_TYPE and row[CSV_COL_ENTRY_TYPE] else ""
        return {"jp": jp, "en": en, "speaker": speaker, "entry_type": entry_type}
    except Exception as e:
        return {"error": str(e)}

@eel.expose
def get_next_review_item():
    global current_review_idx
    if current_review_idx < len(review_items):
        item = review_items[current_review_idx]
        current_review_idx += 1
        return item
    return None

@eel.expose
def get_deepl_suggestion(text):
    text = _raw_text(text)
    key = cm.get_key("deepl_api_key")
    if not key:
        return "No DeepL key configured."
    cached = cm.get_cached("deepl", text)
    if cached:
        return cached
    target_lang = cm.config.get("deepl_target_lang", "EN-US")
    res = DeepLClient(key).translate(text, target_lang=target_lang)
    if "text" in res:
        cm.set_cached("deepl", text, res["text"])
        return res["text"]
    return f"Error: {res.get('error')}"

# Set True to also run the punctuation QA on editor-chat replies. Off by default: in chat the
# user may deliberately ask for a question or a trailing line, and a retry would undo that.
QA_PUNCT_IN_CHAT = False

# Writes the exact system+user text of the most recent AI call to last_ai_request_chat.txt /
# last_ai_request_batch.txt next to main.py, so you can read what the model was actually sent.
# Set to False once you no longer need it.
VOICE_DEBUG_DUMP = True


def _dump_ai_request(kind, messages):
    if not VOICE_DEBUG_DUMP:
        return
    try:
        path = os.path.join(BASE_DIR, f"last_ai_request_{kind}.txt")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:  # LF only: text-mode on Windows turned CRLF in the JP into '\r\r\n'
            for m in messages:
                fh.write(f"===== {str(m.get('role', '?')).upper()} =====\n{str(m.get('content', '')).replace(chr(13) + chr(10), chr(10))}\n\n")
    except Exception as e:
        print(f"[voice] debug dump failed: {e!a}")


def _voice_example_count(block):
    sect = block.split("APPROVED TRANSLATIONS", 1)[1] if "APPROVED TRANSLATIONS" in block else ""
    return len([b for b in sect.split("\n\n") if "JP:" in b])


def _ai_log(kind, **fields):
    """One line per AI call -> ai_call_log.jsonl next to main.py (see src/ai_log.py).
    test_voice_context.py turns that file into ddon_report.txt."""
    try:
        ai_log.log_call(BASE_DIR, dict(kind=kind, test_mode=_test_mode(), **fields))
    except Exception as e:
        print(f"[ai_log] {e!a}")


def _voice_summary(block, speaker):
    """One-line, ASCII-safe description of the voice block an AI call received."""
    sect = block.split("APPROVED TRANSLATIONS", 1)[1] if "APPROVED TRANSLATIONS" in block else ""
    n_ex = len([b for b in sect.split("\n\n") if "JP:" in b])
    arch = _speaker_archetype_map().get(speaker, "-")
    note = "yes" if _speaker_note_for(speaker) else "no"
    return f"archetype={arch!a} speaker_note={note} examples={n_ex} chars={len(block)}"


def _should_bypass_tm(item, item_id, skip_pretranslated, settings):
    """A re-run of an entry that already holds a translation wants a FRESH translation; otherwise the TM
    returns the earlier output as an exact match and the AI never runs.
    Default (setting bypass_tm_on_rerun true): bypass only for entries still in 'pre-translated' status, so
    approved/human translations are never replaced. Set it to "all" to bypass for every entry that already has
    a translation (useful for testing; it WILL replace approved text). Set it to false to disable."""
    mode = (settings or {}).get("bypass_tm_on_rerun", True)
    if _test_mode():
        mode = "all"
    if skip_pretranslated or not mode:
        return False
    ent = translation_manager.entries.get(item_id)
    if mode == "all":
        return bool(ent) or bool((item.get("en") or "").strip())
    return bool(ent) and getattr(ent, "status", "") == "pre-translated"


def _speaker_archetype_map():
    m = dict(cm.user_settings.get("speaker_archetypes", {}) or {})
    m.update(cm.config.get("speaker_archetypes", {}) or {})
    return {k: v for k, v in m.items() if v}


def _speaker_note_for(speaker):
    if not speaker:
        return ""
    n = (cm.config.get("speaker_notes", {}) or {}).get(speaker) \
        or (cm.user_settings.get("speaker_notes", {}) or {}).get(speaker) or ""
    return n.strip()


def _voice_block_for(speaker, archetype_key, jp_text, example_index=None, sys_prompt=""):
    """The ONE place the character context is built (chat and batch both call this).
    Archetype `ai_notes` (fallback: `notes`) + speaker note + approved TM examples."""
    spk_map = _speaker_archetype_map()
    archetype_key = archetype_key or spk_map.get(speaker, "")
    archetypes = cm.archetypes.get("archetypes", {})
    examples_text = ""
    if speaker:
        try:
            idx = example_index
            if idx is None:
                tm_inst, _m, _s = _get_tm_components()
                idx = vc.get_index(tm_inst.entries, spk_map)
            examples_text = vc.format_examples(idx.pick(speaker, archetype_key, jp_text or "", n=3))
        except Exception as e:
            print(f"[voice] example lookup failed: {e!a}")
    # when the system prompt already states the voice/punctuation rules, use the short header
    short = "CHARACTER VOICE (word choice only" in (sys_prompt or "")
    return vc.build_voice_block(speaker, archetype_key, archetypes, _speaker_note_for(speaker), examples_text,
                                short_header=short)


def _early_modern_exempt(speaker, archetype_key=""):
    """Exempt only when the speaker note names thou/thee as a WHOLE WORD, or the archetype carries
    `allow_early_modern` (AB, The White Dragon). The old test was a substring match
    (`"thou" in note`), which fired on "without" / "thoughtful" and exempted 12 speakers by accident."""
    import re as _re
    if not speaker:
        return False
    if _re.search(r"\b(?:thou|thee|thy|thine)\b|shakespear", _speaker_note_for(speaker), _re.I):
        return True
    key = archetype_key or _speaker_archetype_map().get(speaker, "")
    rec = (cm.archetypes.get("archetypes", {}) or {}).get(key) or {}
    return bool(rec.get("allow_early_modern"))


def _review_reply(reply, jp_text, speaker, check_punct=True, archetype_key=""):
    """Return (flags, correction_notes) for a model reply."""
    flags, notes = [], []
    if not _early_modern_exempt(speaker, archetype_key) and _contains_early_modern(reply):
        flags.append("early_modern")
        notes.append("Rewrite in archaized modern English: modern 'you'/'your', no thou/thee, no -est/-eth verb forms.")
    if check_punct and jp_text:
        for code, msg in vc.punct_issues(jp_text, reply):
            flags.append(code)
            notes.append(msg)
    return flags, notes


def _feedback_messages(base_messages, reply, notes):
    fb = ("Your reply needs a correction:\n- " + "\n- ".join(notes) +
          "\nKeep your wording wherever it is already fine. Reply with the corrected translation only.")
    return list(base_messages) + [{"role": "assistant", "content": reply}, {"role": "user", "content": fb}]


@eel.expose
def send_ai_chat(message, history, current_jp="", speaker="", archetype_key=""):
    current_jp = _raw_text(current_jp)
    key = cm.get_key("openrouter_api_key")
    if not key:
        return "Error: No OpenRouter key found."

    model = cm.user_settings.get("selected_openrouter_model", "openrouter/auto")
    sys_prompt = (cm.config.get("ai_prompt") or DEFAULT_AI_PROMPT)

    # Character context goes in the system prompt ONCE (it used to be appended to the last
    # user message as well, which double-weighted the notes).
    character_context_str = _voice_block_for(speaker, archetype_key, current_jp or "", sys_prompt=sys_prompt)
    if "{character_voice_note}" in sys_prompt:
        sys_prompt = sys_prompt.replace("{character_voice_note}", character_context_str)
    elif character_context_str:
        sys_prompt += f"\n\n{character_context_str}"

    if current_jp:
        le = _get_lore_engine()
        if le:
            anach_hits = le.scan_anachronisms(current_jp)
            if anach_hits:
                sys_prompt += "\n\nSUGGESTED ARCHAIC ALTERNATIVES (use these instead of modern words if appropriate):\n"
                for word, suggestion, is_ddon in anach_hits:
                    if suggestion:
                        sys_prompt += f"- Instead of '{word}', consider '{suggestion}'\n"

            relevant_terms = le.scan_text_with_source(current_jp)
            if relevant_terms:
                _jps = [t[0] for t in relevant_terms]
                relevant_terms = [t for t in relevant_terms if not any(t[0] != o and t[0] in o for o in _jps)]
            if relevant_terms:
                dd1_terms = [(jp, en) for jp, en, src in relevant_terms if src == "dd1"]
                other_terms = [(jp, en) for jp, en, src in relevant_terms if src == "other"]
                lore_terms = [(jp, en) for jp, en, src in relevant_terms if src == "lore"]
                sys_prompt += "\n\nMANDATORY GLOSSARY TERMS FOR THIS LINE:\n"
                for jp, en in dd1_terms:
                    sys_prompt += f"- {jp} MUST be translated as '{en}' (DD1 vocab — preferred)\n"
                for jp, en in other_terms:
                    sys_prompt += f"- {jp} SHOULD be translated as '{en}' (other vocab — lower priority)\n"
                for jp, en in lore_terms:
                    sys_prompt += f"- {jp} MUST be translated as '{en}'\n"

    sys_prompt += _target_language_instruction()

    request_history = list(history or [])
    if not request_history:
        request_history.append({"role": "user", "content": message})

    # A chat reply depends on the complete conversation and current editor
    # context, not just the last message.
    cache_material = json.dumps(
        {"model": model, "system": sys_prompt, "history": request_history},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    cache_key = f"chat::{hashlib.sha256(cache_material.encode('utf-8')).hexdigest()}"
    cached = cm.get_cached("openrouter", cache_key)
    if cached and not vc.is_bad_reply(cached):
        return cached

    def chat_with_upstream_retry(messages):
        """Retry one transient upstream failure after a brief backoff."""
        result = {}
        for attempt in range(2):
            result = OpenRouterClient(key).chat(messages, model=model)
            if "upstream error" not in str(result.get("error", "")).lower() or attempt:
                return result
            print("[send_ai_chat] Upstream error; retrying in 2 seconds.")
            time.sleep(2)
        return result

    base_messages = [{"role": "system", "content": sys_prompt}] + request_history
    _dump_ai_request("chat", base_messages)

    try:
        res = chat_with_upstream_retry(base_messages)

        if "text" in res:
            response_text = vc.clean_reply(res["text"], current_jp)
            first_text = response_text
            flags, notes = _review_reply(response_text, current_jp, speaker, check_punct=QA_PUNCT_IN_CHAT, archetype_key=archetype_key)
            if notes:
                print(f"[send_ai_chat] QA flags {flags} for speaker {speaker!a}: {response_text[:80]!a}")
                res2 = chat_with_upstream_retry(_feedback_messages(base_messages, response_text, notes))
                if "text" in res2 and not vc.is_bad_reply(res2["text"]):
                    response_text = vc.clean_reply(res2["text"], current_jp)
            if vc.is_bad_reply(response_text):
                return "Error: the model returned an unusable reply. Please try again."
            _ai_log("chat", outcome="ok", speaker=speaker, archetype=archetype_key or _speaker_archetype_map().get(speaker, ""), model=model, jp=current_jp, user=str(message)[:500], first_output=first_text, output=response_text, qa_flags=flags, retried=bool(notes), model_used=res.get("model"), elapsed=res.get("elapsed"))
            cm.set_cached("openrouter", cache_key, response_text)
            return response_text
        else:
            error_msg = res.get('error', 'Unknown OpenRouter error')
            _ai_log("chat", outcome="error", speaker=speaker, model=model, jp=current_jp, error=error_msg, raw=res.get("raw"), elapsed=res.get("elapsed"))
            return error_msg
    except Exception as e:
        error_msg = f"Exception: {str(e)}"
        return error_msg

# =============================================================================
# APPLY FIX
# =============================================================================

@eel.expose
def flush_csv_writes():
    """Flush pending CSV writes to disk."""
    global pending_csv_writes
    cm.save_memory()
    if not pending_csv_writes:
        return {"ok": True, "written": 0}

    normalized_writes = {}
    for path, writes in pending_csv_writes.items():
        normalized_path = os.path.normpath(path)
        normalized_writes.setdefault(normalized_path, []).extend(writes)
    pending_csv_writes = normalized_writes

    written_files = 0
    written_paths = []
    for path, writes in pending_csv_writes.items():
        try:
            raw, dialect, rows = _read_csv(path)
            for r_idx, new_text in writes:
                if r_idx < len(rows):
                    rows[r_idx][3] = new_text
            import csv as _csv
            # Override dialect quoting to use QUOTE_MINIMAL and CRLF record terminators.
            dialect.quoting = _csv.QUOTE_MINIMAL
            dialect.quotechar = '"'
            dialect.lineterminator = '\r\n'
            with open(path, 'w', encoding='utf-8-sig', newline='') as f:
                writer = _csv.writer(f, dialect=dialect)
                writer.writerows(rows)
            mark_file_written(path)  # Mark as written by app
            written_files += 1
            written_paths.append(path)
        except Exception as e:
            print(f"Error flushing CSV {path}: {e}")
            return {"ok": False, "error": str(e)}

    pending_csv_writes.clear()
    # Invalidate the cached CSV rows for any file we just wrote, so subsequent
    # reads (e.g. get_row_text used by the editor's async refresh) return the
    # on-disk contents instead of the pre-write (stale) data. Without this, the
    # editor could overwrite an approved translation with the pre-translation
    # text that was cached before the write -- making approved text "vanish"
    # when switching between entries.
    with _csv_cache_lock:
        for p in written_paths:
            _csv_cache.pop(p, None)
    return {"ok": True, "written": written_files}

@eel.expose
def apply_fix(item_id, new_text, force=False, user="translator"):
    """Write corrected text to CSV. Returns {"ok": bool, "error": str|None}."""
    new_text = _raw_text(new_text)
    global review_items, pending_csv_writes, review_queues

    item = None
    if isinstance(item_id, str) and (item_id.startswith("SEARCH_") or item_id.startswith("MANUAL_")):
        for i in review_items:
            if i["id"] == item_id:
                item = i
                break
    else:
        # Entry ids are now stable "file::row" strings (e.g. "170.csv::77"),
        # not sequential integers. Match by id directly first.
        for i in review_items:
            if i["id"] == item_id:
                item = i
                break

        # Fallback: a purely-numeric id means a sequential index (legacy/manual mode)
        if not item and isinstance(item_id, (str, int)) and str(item_id).isdigit():
            idx = int(item_id) - 1
            if 0 <= idx < len(review_items):
                item = review_items[idx]

        # Fallback: "file::row" id not present in review_items — resolve from disk
        if not item and isinstance(item_id, str) and "::" in item_id:
            file_part, _, row_part = item_id.partition("::")
            try:
                row_idx = int(row_part)
            except ValueError:
                row_idx = -1

            # CSV-loaded manual queues use MANUAL_<row> as their UI/cache ID,
            # while translation history uses the stable filename::row ID.
            # Resolve that history ID against the loaded queue before searching
            # configured folders, since the selected CSV may be outside them.
            matching_items = [
                candidate for candidate in review_items
                if os.path.basename(candidate.get("path", "")) == file_part
                and candidate.get("row") == row_idx
            ]
            if len(matching_items) == 1:
                item = matching_items[0]

            # Find the CSV path that ends with file_part
            match_path = None
            if not item:
                for folder in cm.user_settings.get("folders", []) or []:
                    if not os.path.isdir(folder):
                        continue
                    for root, _d, files in os.walk(folder):
                        for name in files:
                            if name == file_part:
                                match_path = os.path.join(root, name)
                                break
                        if match_path:
                            break
                    if match_path:
                        break
            if not item and match_path and row_idx >= 0:
                try:
                    _, _, rows = _read_csv_cached(match_path)
                    if row_idx < len(rows):
                        row = rows[row_idx]
                        jp_source = row[CSV_COL_JP] if len(row) > CSV_COL_JP else ""
                        item = {
                            "id": item_id,
                            "speaker": row[CSV_COL_SPEAKER].strip() if len(row) > CSV_COL_SPEAKER else "Unknown",
                            "jp": jp_source,
                            "en": row[CSV_COL_EN] if len(row) > CSV_COL_EN else "",
                            "category": "MANUAL",
                            "path": match_path,
                            "row": row_idx,
                            "entry_type": row[CSV_COL_ENTRY_TYPE].strip() if len(row) > CSV_COL_ENTRY_TYPE else "",
                        }
                except Exception as e:
                    print(f"[apply_fix] Failed to resolve {item_id} from disk: {e}")

    if not item:
        return {"ok": False, "error": f"Item {item_id} not found."}

    # Update the item in review_items to reflect the saved translation
    item["en"] = new_text

    # Always update the in-memory fix dictionary
    cm.memory[item["jp"]] = new_text

    # Track translation in translation manager.
    # Use the stable file::row id (item_id) so this entry matches the one
    # created by pretranslate and the approve step that follows. Using a
    # source-text hash here would create a separate entry, leaving the
    # pretranslate entry (keyed by file::row) to be approved instead.
    entry_id = item_id
    print(f"[apply_fix] Using entry_id={entry_id} (file::row)")
    print(f"[apply_fix] Tracking translation for item {item_id}")
    item_path = os.path.normpath(item.get('path') or '')
    item['path'] = item_path
    try:
        row_idx = int(item.get('row'))
    except (TypeError, ValueError):
        return {"ok": False, "error": f"Invalid row index: {item.get('row')}"}
    item['row'] = row_idx
    print(f"[apply_fix]   path: {item_path}, row: {row_idx}")
    print(f"[apply_fix]   TM entries before: {len(translation_manager.entries)}")
    translation_manager.submit_translation(
        entry_id=entry_id,
        source_text=item["jp"],
        translated_text=new_text,
        translator=user,
        file_path=item_path,
        row_index=row_idx,
        speaker=item.get("speaker"),
        entry_type=item.get("entry_type")
    )
    print(f"[apply_fix]   TM entries after: {len(translation_manager.entries)}")
    print(f"[apply_fix]   TM logs: {len(translation_manager.logs)}")

    # Respect Preview Mode - don't write to disk if user is just reviewing
    if cm.user_settings.get("preview_mode", False) if hasattr(cm, 'user_settings') else False:
        cm.save_all()
        return {"ok": True}

    # Length validation (skipped when forced)
    if not force:
        limit    = list(cm.config.get("presets", {"Standard": 50}).values())[0]
        overlong = [
            i + 1 for i, line in enumerate(new_text.splitlines())
            if engine.get_simulated_len(line.replace('★', '')) > limit
        ]
        if overlong:
            ln  = ", ".join(str(n) for n in overlong)
            return {"ok": False, "error": f"Line(s) {ln} exceed the {limit}-char limit. Use FORCE_SAVE to override."}

    # Strip ★ character (lore marker) before saving to CSV
    text_to_save = new_text.replace('★', '')
    # Add to pending writes for batch processing
    pending_csv_writes.setdefault(item["path"], []).append((item["row"], text_to_save))
    
    # Auto-flush for single items (can be optimized later)
    return flush_csv_writes()

# --- endpoint for Translate CSV parity ---
@eel.expose
def load_csv_for_translation(filepath=None):
    import tkinter as tk
    from tkinter import filedialog
    
    if not filepath:
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True) # Force focus over Eel window
        filepath = filedialog.askopenfilename(
            title="Select CSV to Translate",
            filetypes=[("CSV Files", "*.csv"), ("All Files", "*.*")]
        )
        root.destroy()
        
    if not filepath:
        return None
        
    try:
        _, _, rows = _read_csv_cached(filepath)
        global review_items, current_review_idx
        review_items = []
        current_review_idx = 0
        
        for i, row in enumerate(rows):
            if len(row) < 3: 
                continue
            jp_text = row[CSV_COL_JP]
            if not jp_text.strip(): 
                continue
            
            en_text  = row[CSV_COL_EN] if len(row) > CSV_COL_EN else ""
            speaker  = row[CSV_COL_SPEAKER].strip() if len(row) > CSV_COL_SPEAKER and row[CSV_COL_SPEAKER].strip() else "Unknown"
            category = row[CSV_COL_ENTRY_TYPE].strip() if len(row) > CSV_COL_ENTRY_TYPE and row[CSV_COL_ENTRY_TYPE].strip() else "MANUAL"
            
            # Load all rows with Japanese text, regardless of translation status
            # This allows users to review and edit completed translations
            review_items.append({
                "id": f"MANUAL_{i}",
                "speaker": speaker,
                "jp": jp_text,
                "en": en_text,
                "category": category,
                "entry_type": category,  # Use category as entry_type
                "path": filepath,
                "row": i  # i is the actual row index in the CSV file
            })
        _save_review_items()
        cm.user_settings["review_items_source"] = "csv_load"
        cm.save_user_settings()
        return len(review_items)
    except Exception as e:
        return {"error": str(e)}

# =============================================================================
# INITIALIZATION
# =============================================================================

# Clean up old approve/reject log entries and update usernames on startup
try:
    translation_manager.cleanup_old_approval_logs()
    print("[INIT] Cleaned up old approve/reject log entries")
except Exception as e:
    print(f"[INIT] Error cleaning up old logs: {e}")

try:
    if hasattr(cm, 'user_settings') and 'sync_nickname' in cm.user_settings:
        translation_manager.update_all_log_usernames(cm.user_settings['sync_nickname'])
        print(f"[INIT] Updated log usernames to {cm.user_settings['sync_nickname']}")
except Exception as e:
    print(f"[INIT] Error updating log usernames: {e}")

# =============================================================================
# PREFETCH MANAGER
# =============================================================================
from src.prefetch_manager import PrefetchManager

# Initialize TM components before PrefetchManager so they're available
_get_tm_components()

_prefetch_mgr = PrefetchManager(lore_engine_getter=_get_lore_engine, language=initial_language, get_adjacent_context_getter=lambda: get_adjacent_context, gloss_engine_getter=_get_gloss_engine, tm_getter=lambda: (_tm_instance, _tm_matcher, _tm_lock))
_prefetch_mgr.start()

@eel.expose
def start_prefetch(category, items, current_idx, depth=3):
    """Start prefetching the next N entries after current index.

    Args:
        category: Category name
        items: List of items to prefetch
        current_idx: Current index
        depth: Number of entries to prefetch
    """
    try:
        _prefetch_mgr.update_current_idx(category, current_idx)
        _prefetch_mgr.prefetch_next(category, items, current_idx, depth)
        return True
    except Exception as e:
        print(f"[start_prefetch] Error: {e}")
        return False

@eel.expose
def fetch_deepl_batch(category, items, start_idx, count=20):
    """Fetch DeepL translations for a batch of entries starting from start_idx.

    Runs the (network-bound) loop in a background thread so it never blocks
    Eel's main thread — otherwise the preview image (and every other exposed
    call) would queue behind this synchronous DeepL loop and only render once
    it finished.

    Args:
        category: Category name
        items: List of items
        start_idx: Starting index
        count: Number of entries to fetch (default 20)
    """
    print(f"[fetch_deepl_batch] CALLED with category={category}, start_idx={start_idx}, count={count}")

    def _run():
        try:
            from src.api_handler import DeepLClient

            def _notify_suggestion(idx, translation, item_id):
                def _on_error(error, stack):
                    print(
                        f"[fetch_deepl_batch] UI callback failed for idx={idx}: "
                        f"{error}\n{stack}"
                    )

                try:
                    eel.deepl_suggestion_ready(idx, translation, item_id)(
                        callback=lambda _value: None,
                        error_callback=_on_error,
                    )
                except Exception as e:
                    print(f"[fetch_deepl_batch] Could not notify UI for idx={idx}: {e}")

            key = cm.get_key("deepl_api_key")
            if not key:
                print(f"[fetch_deepl_batch] No DeepL key configured")
                return

            target_lang = cm.config.get("deepl_target_lang", "EN-US")
            end_idx = min(start_idx + count, len(items))

            # Build the list of entries that actually need a fetch: skip any
            # whose prefetch cache already holds a suggestion (keyed by stable
            # identity) or whose JP text is already in the persistent DeepL
            # cache. Only these are sent to the network — already-extant
            # entries are excluded up front rather than looped over and skipped.
            to_fetch = []
            already_cached = []
            for i in range(start_idx, end_idx):
                item = items[i]
                if not item.get('jp'):
                    continue
                cache_key = _prefetch_mgr._cache_key(category, i, item)
                existing = _prefetch_mgr._cache.get(cache_key, {})
                if existing.get('deepl_suggestion'):
                    # Already in prefetch cache — push it to the UI so the box
                    # populates even though we skip the network call.
                    already_cached.append((i, item, existing['deepl_suggestion']))
                    continue
                persistent = cm.get_cached("deepl", item['jp'])
                if persistent:
                    # In persistent DeepL cache but not prefetch cache — push it
                    # and also record it in the prefetch cache for next time.
                    already_cached.append((i, item, persistent))
                    cached = _prefetch_mgr._cache.get(cache_key, {})
                    cached['deepl_suggestion'] = persistent
                    cached['timestamp'] = time.time()
                    _prefetch_mgr._cache[cache_key] = cached
                    continue
                to_fetch.append((i, item, cache_key))

            # Emit callbacks for entries that were already cached so the DeepL box
            # populates immediately instead of staying on the loading placeholder.
            for i, item, translation in already_cached:
                _notify_suggestion(i, translation, item.get('id'))

            if not to_fetch:
                print(f"[fetch_deepl_batch] Nothing to fetch for indices {start_idx}-{end_idx-1} (all cached)")
                _prefetch_mgr._save_cache_to_file()
                return

            print(f"[fetch_deepl_batch] Fetching DeepL for {len(to_fetch)} uncached entries of {end_idx - start_idx} in range {start_idx}-{end_idx-1}")

            for i, item, cache_key in to_fetch:
                try:
                    cached_deepl = cm.get_cached("deepl", item['jp'])
                    if cached_deepl:
                        translation = cached_deepl
                        print(f"[fetch_deepl_batch] idx={i}: using cached translation")
                    else:
                        res = DeepLClient(key).translate(item['jp'], target_lang=target_lang)
                        if "text" in res:
                            translation = res["text"]
                            cm.set_cached("deepl", item['jp'], translation)
                        else:
                            translation = None
                            print(f"[fetch_deepl_batch] idx={i}: DeepL error: {res.get('error')}")
                    print(f"[fetch_deepl_batch] idx={i}: {translation[:50] if translation else 'None'}...")
                    # Update prefetch cache with the result (identity key)
                    cached = _prefetch_mgr._cache.get(cache_key, {})
                    cached['deepl_suggestion'] = translation
                    cached['timestamp'] = time.time()
                    _prefetch_mgr._cache[cache_key] = cached
                    # Notify the frontend immediately so the DeepL box populates
                    # without waiting for the poll loop (which only runs ~5s).
                    _notify_suggestion(i, translation, item.get('id'))
                except Exception as e:
                    print(f"[fetch_deepl_batch] Error fetching idx={i}: {e}")

            _prefetch_mgr._save_cache_to_file()
            print(f"[fetch_deepl_batch] Done")
        except Exception as e:
            print(f"[fetch_deepl_batch] Error: {e}")

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return True

@eel.expose
def start_prefetch_all(category, items):
    """Start prefetching all entries in the queue (for local-only operations).

    Args:
        category: Category name
        items: List of items to prefetch

    Returns:
        {"ok": True, "queued": <cache misses>, "total": <item count>}
        A high `queued` count means the cache is cold and the client is computing
        entries for the first time (which is slow) — the frontend shows a warning.
    """
    try:
        total = len(items) if items else 0
        print(f"[start_prefetch_all] Called with category={category}, items={total}")
        queued = _prefetch_mgr.prefetch_all(category, items)
        return {"ok": True, "queued": queued, "total": total}
    except Exception as e:
        print(f"[start_prefetch_all] Error: {e}")
        return {"ok": False, "queued": 0, "total": 0}

@eel.expose
def get_prefetch_cache(category, idx, item_id=None):
    """Get cached prefetch results for a category and index.

    ``item_id`` (the entry's stable identity, e.g. path::row) is used to build a
    cache key that survives queue switches, so switching back to a previously
    processed entry hits the cache instead of reprocessing.
    """
    try:
        print(f"[get_prefetch_cache] Called with category={category}, idx={idx}, item_id={item_id}")
        result = _prefetch_mgr.get_cached(category, idx, item_id)
        print(f"[get_prefetch_cache] Result: {result is not None}, keys={list(result.keys()) if result else 'None'}")
        return result
    except Exception as e:
        print(f"[get_prefetch_cache] Error: {e}")
        return None

@eel.expose
def update_prefetch_cache(category, idx, data, item_id=None):
    """Update the prefetch cache for a specific category and index."""
    try:
        _prefetch_mgr.update_cache(category, idx, data, item_id)
        return True
    except Exception as e:
        print(f"[update_prefetch_cache] Error: {e}")
        return False

@eel.expose
def clear_prefetch_cache():
    """Clear the prefetch cache."""
    try:
        _prefetch_mgr.clear_cache()
        return True
    except Exception as e:
        print(f"[clear_prefetch_cache] Error: {e}")
        return False

@eel.expose
def stop_prefetch():
    """Stop the background prefetch worker and drain its queue.

    Called when the user leaves the editor (e.g. switches to the dashboard or
    runs a dashboard action) so an in-progress precache run doesn't keep
    churning CPU in the background.
    """
    try:
        _prefetch_mgr.stop()
        print("[stop_prefetch] Prefetch worker stopped")
        return True
    except Exception as e:
        print(f"[stop_prefetch] Error: {e}")
        return False

@eel.expose
def clear_gloss_cache():
    """Clear the gloss cache."""
    global _gloss_cache
    try:
        with _gloss_cache_lock:
            _gloss_cache.clear()
        print("[clear_gloss_cache] Gloss cache cleared")
        return True
    except Exception as e:
        print(f"[clear_gloss_cache] Error: {e}")
        return False

# =============================================================================
# TRANSLATION MANAGEMENT
# =============================================================================

@eel.expose
def approve_translation(entry_id, approver="reviewer"):
    """Approve a translation. Returns the updated entry."""
    try:
        entry = translation_manager.approve_translation(entry_id, approver)
        if entry:
            return {"ok": True, "entry": entry.to_dict()}
        return {"ok": False, "error": "Entry not found"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def reject_translation(entry_id, reviewer="reviewer", reason=None):
    """Reject a translation. Returns the updated entry."""
    try:
        entry = translation_manager.reject_translation(entry_id, reviewer, reason)
        if entry:
            return {"ok": True, "entry": entry.to_dict()}
        return {"ok": False, "error": "Entry not found"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def get_translation_status(entry_id, path=None, row=None):
    """Get status of a translation entry.

    Status precedence:
      1. Client-created translation data (translation_manager.entries) wins. This is
         the only source for non-approved states (pre-translated, pending, rejected),
         since those are only produced when an entry is added/acted on from the client.
      2. Otherwise fall back to the CSV: if the translation column (row[3]) already has
         content the entry is considered "approved"; if empty it is "untranslated".
    """
    try:
        # 1. Client translation data takes precedence (only source of non-approved states).
        if entry_id and entry_id in translation_manager.entries:
            status = translation_manager.get_entry_status(entry_id)
            entry = translation_manager.entries[entry_id]
            return {"ok": True, "status": status or "untranslated", "entry": entry.to_dict()}

        # 2. Fall back to the CSV contents.
        if path and row is not None:
            try:
                _, _, rows = _read_csv_cached(path)
                ri = int(row)
                if 0 <= ri < len(rows):
                    en = rows[ri][3] if len(rows[ri]) > 3 else ""
                    if en and en.strip():
                        return {"ok": True, "status": "approved"}
            except Exception:
                pass
        return {"ok": True, "status": "untranslated"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def add_translation_comment(entry_id, user, text, parent_id=None, history_entry_id=None):
    """Add a comment to a translation entry.
    
    Args:
        entry_id: The translation entry ID
        user: Username adding the comment
        text: Comment text
        parent_id: For threaded comments (replies)
        history_entry_id: If specified, attach to this specific history entry.
                        If None, attach to the most recent history entry.
    """
    try:
        comment = translation_manager.add_comment(entry_id, user, text, parent_id, history_entry_id)
        return {"ok": True, "comment": comment.to_dict()}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def get_translation_comments(entry_id):
    """Get all comments for a translation entry."""
    try:
        comments = translation_manager.get_comments(entry_id)
        return {"ok": True, "comments": [c.to_dict() for c in comments]}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def vote_translation(entry_id, user, vote):
    """Vote on a translation (+1 for upvote, -1 for downvote)."""
    try:
        vote_obj = translation_manager.vote_translation(entry_id, user, vote)
        score = translation_manager.get_vote_score(entry_id)
        return {"ok": True, "vote": vote_obj.to_dict(), "score": score}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def save_translation_history(entry_id, jp_text, en_text, speaker=None, entry_type=None, translator=None, file_path=None, row_index=None):
    """Save translation history without writing to CSV (for Save button)."""
    jp_text = _raw_text(jp_text)
    en_text = _raw_text(en_text)
    try:
        # Use the passed entry_id (file::row) so it matches the pretranslate /
        # apply_fix entry and the approve step. Do NOT regenerate a source-text
        # hash here, or the history/approve would key to a different entry.
        print(f"[save_translation_history] Using entry_id={entry_id} (file::row), translator={translator}, file_path={file_path}")
        # Track in translation manager (saves history)
        print(f"[save_translation_history] Calling submit_translation with translator={translator or user}")
        translation_manager.submit_translation(
            entry_id=entry_id,
            source_text=jp_text,
            translated_text=en_text,
            translator=translator or user,
            file_path=file_path,
            row_index=row_index,
            speaker=speaker,
            entry_type=entry_type
        )
        print(f"[save_translation_history] submit_translation completed, logs count={len(translation_manager.logs)}")
        return {"ok": True, "entry_id": entry_id}
    except Exception as e:
        print(f"[save_translation_history] Error: {e}")
        return {"ok": False, "error": str(e)}

@eel.expose
def get_translation_history(entry_id):
    """Get translation history for an entry."""
    try:
        history = translation_manager.get_translation_history(entry_id)
        status = translation_manager.get_entry_status(entry_id)
        return {"ok": True, "history": [h.to_dict() for h in history], "status": status}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def cleanup_old_approval_logs():
    """Remove old approve/reject log entries from the database."""
    try:
        translation_manager.cleanup_old_approval_logs()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def update_all_log_usernames(new_username):
    """Update all log entries to use the new username."""
    try:
        translation_manager.update_all_log_usernames(new_username)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def get_recent_translation_activity(limit=50):
    """Get recent translation activity across all entries."""
    try:
        activity = translation_manager.get_recent_activity(limit)
        return {"ok": True, "activity": [a.to_dict() for a in activity]}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def get_translation_stats():
    """Get overall translation statistics."""
    try:
        stats = translation_manager.get_stats()
        return {"ok": True, "stats": stats}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def get_entries_by_status(status):
    """Get all entries with a specific status."""
    try:
        entries = translation_manager.get_entries_by_status(status)
        return {"ok": True, "entries": [e.to_dict() for e in entries], "count": len(entries)}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def get_unapproved_entries_with_comments():
    """Get all unapproved entries with comment count."""
    try:
        entries = translation_manager.get_unapproved_entries_with_comments()
        return {"ok": True, "entries": entries, "count": len(entries)}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def get_pretranslated_unapproved_entries():
    """Get pre-translated unapproved entries with comment count.

    Scoped to the entries currently loaded in the editor queue (review_items),
    so re-running pre-translate over a small trigger match doesn't surface every
    pre-translated entry from earlier runs across all files.
    """
    try:
        queued_ids = {it.get("id") for it in review_items if it.get("id")}
        all_entries = translation_manager.get_pretranslated_unapproved_entries()
        entries = [e for e in all_entries if e.get("entry", {}).get("id") in queued_ids]
        return {"ok": True, "entries": entries, "count": len(entries)}
    except Exception as e:
        return {"ok": False, "error": str(e)}

# =============================================================================
# GITHUB SYNC
# =============================================================================

@eel.expose
def sync_push():
    """Manually push local translation data to GitHub."""
    try:
        # Check if configured
        if not github_sync.is_configured():
            return {"ok": False, "error": "GitHub sync not configured. Please set up GitHub token and repository in Options."}
        
        # Get counts for status message
        entry_count = len(translation_manager.get_approved_entries())
        log_count = len(translation_manager.get_translation_logs())
        comment_count = len(translation_manager.get_comment_log())
        
        if entry_count == 0:
            return {"ok": False, "error": f"No entries to sync. Have you approved/rejected any translations?\nTM Status: {entry_count} entries, {log_count} logs, {comment_count} comments"}
        
        result = github_sync.sync_push(translation_manager)
        return {
            "ok": result.get("success", False), 
            "message": f"Push {'successful' if result.get('success') else 'failed'}. Synced {entry_count} entries, {log_count} logs, {comment_count} comments.",
            "debug": result.get("debug", []),
            "sync_error": result.get("error")
        }
    except Exception as e:
        import traceback
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc()}

@eel.expose
def sync_pull():
    """Manually pull translation data from GitHub and merge with local."""
    try:
        # sync_pull invokes the glossary reload hook (registered at startup)
        # only when a glossary-affecting file actually changed on the hub, so an
        # unchanged pull does not wipe the prefetch cache.
        result = github_sync.sync_pull(translation_manager)
        success = result.get("success", False) if isinstance(result, dict) else result
        return {"ok": success, "message": "Pull successful" if success else "Pull failed"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@eel.expose
def startup_sync():
    """Run a GitHub pull at app startup and report progress to the frontend.

    Returns a dict with 'ok' and 'message'.     Progress is streamed to the UI via updateStartupSyncStatus so the startup
    sync window can show what's happening.
    If sync is not configured, returns immediately with ok=True and a notice.
    """
    try:
        if not github_sync.is_configured():
            try:
                _call_js("updateStartupSyncStatus", "GitHub sync not configured - skipping startup fetch")
            except Exception:
                pass
            return {"ok": True, "message": "Sync not configured", "skipped": True}

        def _progress(msg):
            try:
                _call_js("updateStartupSyncStatus", msg)
            except Exception:
                pass

        try:
            _call_js("updateStartupSyncStatus", "Starting startup fetch from GitHub...")
        except Exception:
            pass

        result = github_sync.sync_pull(translation_manager, progress_callback=_progress)
        success = result.get("success", False) if isinstance(result, dict) else result
        # sync_pull invokes the glossary reload hook (registered at startup) only
        # when a glossary-affecting file actually changed on the hub, so an
        # unchanged pull does not wipe the prefetch cache.
        return {"ok": success, "message": "Startup fetch complete" if success else "Startup fetch failed"}
    except Exception as e:
        import traceback
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc()}

@eel.expose
def sync_config_files():
    """Manually push config files (vocab, archetypes) to GitHub."""
    try:
        # Check if configured
        if not github_sync.is_configured():
            return {"ok": False, "error": "GitHub sync not configured. Please set up GitHub token and repository in Options."}
        
        # Create a dummy translation manager for config sync
        result = github_sync.sync_push(None)  # Pass None to only sync config files
        return {
            "ok": result.get("success", False), 
            "message": f"Config files push {'successful' if result.get('success') else 'failed'}.",
            "debug": result.get("debug", [])
        }
    except Exception as e:
        print(f"[sync_config_files] Error: {e}")
        return {"ok": False, "error": str(e)}

@eel.expose
def get_sync_status():
    """Get current sync configuration status."""
    try:
        return {
            "ok": True,
            "configured": github_sync.is_configured(),
            "repo": cm.user_settings.get('github_repo', ''),
            "nickname": cm.user_settings.get('sync_nickname', ''),
            "language": cm.language,
            "auto_sync": cm.user_settings.get('sync_auto', False) if hasattr(cm, 'user_settings') else False,
            "interval": cm.config.get('sync_interval', 30)
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}

# =============================================================================
# SEARCH
# =============================================================================

@eel.expose
def clear_queue():
    """Clear the current review queue AND all batch-derived queues."""
    global review_items, review_queues
    review_items = []
    _save_review_items()
    for q in review_queues.values():
        q.clear()
    _save_review_queues()
    return True

@eel.expose
def clear_pretranslate_cache():
    """Clear the persistent OpenRouter/DeepL translation cache used by
    pre-translate (stored in config/<lang>/cache.json under 'openrouter' and
    'deepl' keys). Returns the number of entries removed."""
    removed = 0
    for service in ("openrouter", "deepl"):
        if service in cm.cache and isinstance(cm.cache[service], dict):
            removed += len(cm.cache[service])
            cm.cache[service] = {}
    cm.save_cache()
    print(f"[clear_pretranslate_cache] Cleared {removed} cached translation entries")
    return {"ok": True, "removed": removed}

@eel.expose
def bulk_inject(items):
    global review_items
    from src.translation_manager import generate_entry_id
    for item in reversed(items):
        # Generate entry ID from source text (hash-based)
        item["id"] = generate_entry_id(item.get('jp', ''))
        review_items.insert(current_review_idx, item)
    _save_review_items()
    cm.user_settings["review_items_source"] = "search"
    cm.save_user_settings()
    return True

@eel.expose
def perform_search(query, field_col=None):
    if not query:
        return []
    # Normalize path separators so a query typed with '/' (or '\') matches data
    # stored with the opposite separator. CSV paths use backslashes
    # (e.g. "ui\00_message\quest\q60200015.gmd"), but users often type or paste
    # forward slashes — without this, an existing entry key returns 0 results.
    query_norm = query.replace('/', '\\')
    query_lc   = query_norm.lower()
    csv_files = _get_csv_files(cm.user_settings.get("folders", []) if hasattr(cm, 'user_settings') else [])
    results   = []
    for f_path in csv_files:
        try:
            _, _, rows = _read_csv_cached(f_path)
            for i, row in enumerate(rows):
                if i == 0: continue
                if field_col is None:
                    hits = [(ci, row[ci]) for ci in range(len(row)) if query_lc in row[ci].replace('/', '\\').lower()]
                else:
                    col  = int(field_col)
                    hits = [(col, row[col])] if col < len(row) and query_lc in row[col].replace('/', '\\').lower() else []
                if hits:
                    mc, mv = hits[0]
                    speaker = row[CSV_COL_SPEAKER].strip() if len(row) > CSV_COL_SPEAKER and row[CSV_COL_SPEAKER].strip() else "Unknown"
                    category = row[CSV_COL_ENTRY_TYPE].strip() if len(row) > CSV_COL_ENTRY_TYPE and row[CSV_COL_ENTRY_TYPE].strip() else ""
                    results.append({
                        "file":  os.path.basename(f_path),
                        "path":  f_path,
                        "row":   i,  # i is already the actual row index in the CSV file
                        "col":   mc,
                        "match": mv[:200],
                        "en":    (row[CSV_COL_EN] if len(row) > CSV_COL_EN else "")[:200],
                        "jp":    (row[CSV_COL_JP] if len(row) > CSV_COL_JP else "")[:200],
                        "speaker": speaker,
                        "category": category,
                        "entry_type": category,  # Use category as entry_type for search results
                    })
        except:
            continue
    return results

# =============================================================================
# DIAGNOSTICS — Feature Status
# =============================================================================

@eel.expose
def validate_translation(source: str, translation: str) -> dict:
    """Validate that translation preserves source elements (tags, placeholders)."""
    source = _raw_text(source)
    translation = _raw_text(translation)
    try:
        # Reload tag_map in case it was updated
        source_validator.load_tag_map(cm.config.get("tag_map", {}))
        errors = source_validator.validate_translation(source, translation)
        print(f"[validate_translation] Source: {source[:50]}...")
        print(f"[validate_translation] Translation: {translation[:50]}...")
        print(f"[validate_translation] Errors: {errors}")
        return {"ok": True, "errors": errors}
    except Exception as e:
        print(f"[validate_translation] Error: {e}")
        import traceback
        traceback.print_exc()
        return {"ok": False, "error": str(e)}

@eel.expose
def get_feature_status():
    """Return status of optional features (gloss, DeepL, lore context, etc)."""
    status = {
        "gloss": False,
        "gloss_error": None,
        "deepl": False,
        "deepl_error": None,
        "deepl_key_configured": False,
        "lore_context": False,
        "lore_context_error": None,
        "glossary_path": _get_glossary_path(),
        "gloss_download_available": True,
    }
    
    # Check GlossEngine (Jamdict)
    try:
        ge = _get_gloss_engine()
        status["gloss"] = bool(ge and ge._ensure_ready())
        if not status["gloss"]:
            status["gloss_error"] = "Jamdict or its database could not be initialized"
    except Exception as e:
        status["gloss"] = False
        status["gloss_error"] = str(e)
    
    # Check DeepL
    try:
        deepl_key = cm.get_key("deepl_api_key")
        if deepl_key:
            status["deepl_key_configured"] = True
            try:
                # Test with a simple request
                result = DeepLClient(deepl_key).translate("テスト", target_lang="EN-US")
                status["deepl"] = "text" in result or "error" not in result
                if "error" in result:
                    status["deepl_error"] = result.get("error")
            except Exception as e:
                status["deepl_error"] = f"DeepL API error: {str(e)}"
        else:
            status["deepl_error"] = "No DeepL API key configured"
    except Exception as e:
        status["deepl_error"] = f"Error checking DeepL: {str(e)}"
    
    # Check LoreEngine (for lore_context)
    try:
        le = _get_lore_engine()
        status["lore_context"] = le is not None
        if not le:
            status["lore_context_error"] = "LoreEngine not initialized"
        elif not le.lore_map:
            status["lore_context_error"] = "LoreEngine has no lore_map data"
    except Exception as e:
        status["lore_context"] = False
        status["lore_context_error"] = str(e)
    
    return status

@eel.expose
def download_jamdict_data():
    """Opt-in installation of the optional Jamdict packages and database."""
    try:
        for package_name, spec in (
            ("janome", "janome"),
            ("jamdict", "jamdict>=1.0.0"),
        ):
            try:
                __import__(package_name)
            except ImportError:
                subprocess.check_call([sys.executable, "-m", "pip", "install", spec])

        from src.gloss_engine import (
            _download_jamdict_db,
            _LOCAL_JAMDICT_DB,
            GlossEngine,
        )

        if not os.path.isfile(_LOCAL_JAMDICT_DB):
            if not _download_jamdict_db(_LOCAL_JAMDICT_DB):
                return {"ok": False, "error": "Jamdict database download failed"}

        global _gloss_engine
        with _gloss_engine_lock:
            _gloss_engine = None
        GlossEngine._tok = None
        GlossEngine._jmd = None

        engine = _get_gloss_engine()
        if engine and engine._ensure_ready():
            return {"ok": True, "message": "Jamdict installed and ready"}
        return {"ok": False, "error": "Jamdict installed, but the optional feature could not initialize"}
    except subprocess.CalledProcessError as e:
        return {"ok": False, "error": f"Jamdict package installation failed: {e}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

# =============================================================================
# SHUTDOWN / CLEANUP
# =============================================================================

def is_port_available(port):
    """Check if a port is available for binding."""
    import socket
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(1)
        result = sock.connect_ex(('127.0.0.1', port))
        sock.close()
        return result != 0  # Return True if port is NOT in use
    except:
        return True

def find_available_port(start_port=8000, max_attempts=10):
    """Find an available port starting from start_port."""
    for port in range(start_port, start_port + max_attempts):
        if is_port_available(port):
            print(f"[STARTUP] Found available port: {port}")
            return port
    print(f"[ERROR] No available ports found in range {start_port}-{start_port + max_attempts}")
    return None

@eel.expose
def shutdown_app():
    """Gracefully shutdown the application."""
    print("[SHUTDOWN] App shutdown requested by frontend")
    try:
        _prefetch_mgr.stop()
        print("[SHUTDOWN] Pending prefetch work discarded")
    except Exception as e:
        print(f"[SHUTDOWN] Prefetch stop failed: {e}")

    try:
        # Flush any pending sync data
        if github_sync.is_configured():
            github_sync.flush_on_exit(translation_manager)
    except Exception as e:
        print(f"[SHUTDOWN] Sync flush failed: {e}")
    
    try:
        # Trigger frontend to close
        eel.close()
    except:
        pass
    # Force exit after a short delay
    def do_exit():
        time.sleep(0.5)
        os._exit(0)
    t = threading.Thread(target=do_exit, daemon=True)
    t.start()
    return {"ok": True}

# =============================================================================
# START APP
# =============================================================================

def main():
    print(f"[STARTUP] Starting Dialogue Editor Suite from {WEB_DIR}...")
    print(f"[STARTUP] Web directory: {WEB_DIR}")
    
    # Verify web directory exists
    if not os.path.isdir(WEB_DIR):
        print(f"[ERROR] Web directory not found: {WEB_DIR}")
        return False
    
    # Check for index.html
    index_path = os.path.join(WEB_DIR, 'index.html')
    if not os.path.isfile(index_path):
        print(f"[ERROR] index.html not found: {index_path}")
        return False
    
    print("[STARTUP] Web files verified")
    
    # Initialize Eel
    try:
        print("[STARTUP] Initializing Eel...")
        eel.init(WEB_DIR)
        print("[STARTUP] Eel initialized successfully")
    except Exception as e:
        print(f"[ERROR] Failed to initialize Eel: {e}")
        return False
    
    # Print feature status for debugging
    print("[STARTUP] Checking optional features...")
    status = get_feature_status()
    print(f"[STARTUP] Gloss (Jamdict): {status['gloss']}" + (f" - {status['gloss_error']}" if status['gloss_error'] else ""))
    print(f"[STARTUP] DeepL: {status['deepl']}" + (f" - {status['deepl_error']}" if status['deepl_error'] else ""))
    print(f"[STARTUP] Lore Context: {status['lore_context']}" + (f" - {status['lore_context_error']}" if status['lore_context_error'] else ""))
    print(f"[STARTUP] Glossary path: {status['glossary_path']}")
    
    # Find available port
    port = find_available_port(8000, 10)
    if port is None:
        print("[ERROR] Could not find available port")
        return False
    
    # Eel startup with multiple mode attempts
    startup_successful = False
    modes = ['chrome', 'chrome-app', 'edge', 'default']
    
    for mode in modes:
        try:
            print(f"[STARTUP] Attempting to start with mode: {mode} on port {port}")
            eel.start('index.html', size=(1300, 900), mode=mode, port=port)
            startup_successful = True
            print(f"[STARTUP] Mode '{mode}' started successfully")
            break
        except Exception as e:
            print(f"[STARTUP] Mode '{mode}' failed: {type(e).__name__}: {e}")
            # On Windows, chrome modes might fail but that's OK, we have fallbacks
            if mode in ['chrome', 'chrome-app']:
                continue
            # Try next mode
            continue
    
    if not startup_successful:
        print("[ERROR] Failed to start Eel with any mode")
        return False
    
    return True

# =============================================================================
# TRANSLATION MEMORY DIAGNOSTICS
# =============================================================================

@eel.expose
def tm_test_data_structure():
    """Test TM data structure creation and validation."""
    tm, _, _ = _get_tm_components()
    
    # Create test entry
    test_entry = {
        "source": "テストテキスト",
        "translation": "Test text",
        "context": {"speaker": "Test", "entry_type": "dialogue"},
        "quality": "approved"
    }
    
    entry_id = tm.add_entry(test_entry)
    retrieved = tm.get_entry(entry_id)
    validation = tm.validate_entry(retrieved) if retrieved else False
    
    # Cleanup
    tm.delete_entry(entry_id)
    
    return {
        "ok": True,
        "entry_id": entry_id,
        "retrieved": retrieved,
        "validation": validation,
        "pass": validation is True
    }

@eel.expose
def tm_test_migration():
    """Test migration from old memory.json to new format."""
    tm, _, _ = _get_tm_components()
    
    # Get current memory count
    old_memory = cm.memory.copy()
    old_count = len(old_memory)
    
    # Run migration
    migrated_count = tm.migrate_from_memory(old_memory)
    
    # Check results
    tm_entries_count = len(tm.entries)
    
    return {
        "ok": True,
        "old_count": old_count,
        "migrated_count": migrated_count,
        "tm_entries": tm_entries_count,
        "pass": migrated_count == old_count or old_count == 0
    }

@eel.expose
def tm_test_fuzzy_matching():
    """Test fuzzy matching with various test cases."""
    from src.translation_memory import FuzzyMatcher
    
    matcher = FuzzyMatcher(cm)
    
    test_cases = [
        ("exact match", "テスト", "テスト", 1.0),
        ("minor typo", "テスト", "テストト", 0.9),
        ("word order", "A B C", "B A C", 0.7),
        ("punctuation", "Hello.", "Hello!", 0.95),
        ("tags", "Hello {name}", "Hello {player}", 0.85),
        ("no match", "完全に違う", "totally different", 0.0)
    ]
    
    results = []
    for name, source1, source2, expected in test_cases:
        score = matcher.calculate_similarity(source1, source2)
        results.append({
            "test": name,
            "score": score,
            "expected": expected,
            "pass": abs(score - expected) < 0.15  # Allow 15% tolerance
        })
    
    return {"ok": True, "results": results}

@eel.expose
def tm_test_match_performance():
    """Test fuzzy matching performance with large dataset."""
    from src.translation_memory import FuzzyMatcher
    import time
    
    tm, matcher, _ = _get_tm_components()
    
    # Generate test data
    for i in range(1000):
        tm.add_entry({
            "source": f"Test text {i}",
            "translation": f"Translation {i}",
            "context": {},
            "quality": "approved"
        })
    
    query = "Test text 500"
    start = time.time()
    matches = matcher.find_matches(query, tm.entries, threshold=0.5)
    elapsed = time.time() - start
    
    # Cleanup
    for i in range(1000):
        # Find and delete the test entries
        matches_to_delete = tm.find_by_source(f"Test text {i}")
        for match in matches_to_delete:
            tm.delete_entry(match["id"])
    
    return {
        "ok": True,
        "entry_count": 1000,
        "match_count": len(matches),
        "top_score": matches[0]["score"] if matches else 0,
        "elapsed_ms": elapsed * 1000,
        "pass": elapsed < 1.0  # Should complete in under 1 second
    }

@eel.expose
def tm_test_auto_substitution():
    """Test auto-substitution with various patterns."""
    from src.translation_memory import AutoSubstitutor
    
    sub = AutoSubstitutor(cm)
    
    test_cases = [
        ("placeholders", "Hello {player}", "Bonjour {name}", "Bonjour {player}"),
        ("multiple placeholders", "A {x} B {y}", "X {1} Y {2}", "X {x} Y {y}"),
        ("html tags", "<b>Bold</b>", "<b>Gras</b>", "<b>Gras</b>"),
        ("numbers", "Level 5", "Niveau 3", "Niveau 5"),
        ("mixed", "Hello {player} <br> Level {level}", "Bonjour {name} <br> Niveau {lvl}", "Bonjour {player} <br> Niveau {level}")
    ]
    
    results = []
    for name, source, tm, expected in test_cases:
        result = sub.apply_auto_substitution(source, {"translation": tm})
        results.append({
            "test": name,
            "result": result,
            "expected": expected,
            "pass": result == expected
        })
    
    return {"ok": True, "results": results}

@eel.expose
def tm_find_matches(jp_text: str, threshold: float = 0.5, max_results: int = 10, load_idx=None):
    """Find TM matches for given JP text.

    Returns immediately. The (expensive — ~30s over 55k entries) fuzzy search
    runs in a background thread so it never blocks Eel's main thread; results
    are pushed to the frontend with the search text and reviewer index once computed.
    This keeps the preview image (and every other exposed call) responsive
    instead of queuing behind the synchronous TM scan.
    """
    jp_text = _raw_text(jp_text)
    import time
    start_time = time.time()

    # Normalize jp_text for cache key
    normalized_text = re.sub(r'\s+', ' ', jp_text.strip())
    cache_key = f"{normalized_text}:{threshold}:{max_results}"

    # Check cache first (synchronous, fast)
    with _tm_cache_lock:
        if cache_key in _tm_result_cache:
            cached_matches, cache_time = _tm_result_cache[cache_key]
            if time.time() - cache_time < _tm_cache_ttl:
                elapsed = (time.time() - start_time) * 1000
                print(f"[TM] Cache hit for '{jp_text[:30]}...', elapsed={elapsed:.2f}ms")
                result = {
                    "ok": True,
                    "matches": cached_matches[:max_results],
                    "total_found": len(cached_matches),
                    "cached": True
                }
                # Still notify the frontend so the panel populates (it awaits
                # this call, which now returns instantly).
                try:
                    _call_js("tm_matches_ready", result, jp_text, load_idx)
                except Exception:
                    pass
                return result

    tm, matcher, substitutor = _get_tm_components()

    if not tm.entries:
        elapsed = (time.time() - start_time) * 1000
        print(f"[TM] No entries available, elapsed={elapsed:.2f}ms")
        result = {"ok": True, "matches": [], "message": "No TM entries available"}
        try:
            _call_js("tm_matches_ready", result, jp_text, load_idx)
        except Exception:
            pass
        return result

    # Run the heavy fuzzy search off the main thread.
    def _run_search():
        try:
            matches = matcher.find_matches(jp_text, tm.entries, threshold)
            for match in matches[:max_results]:
                substituted = substitutor.apply_auto_substitution(jp_text, match["entry"])
                match["substituted_translation"] = substituted
                debug_log("TM", f"Match: query='{jp_text}' vs tm_source='{match['entry'].get('source', 'N/A')}', score={match['score']:.2f}")
            elapsed = (time.time() - start_time) * 1000
            print(f"[TM] Found {len(matches)} matches, elapsed={elapsed:.2f}ms")
            with _tm_cache_lock:
                _tm_result_cache[cache_key] = (matches[:max_results], time.time())
            result = {
                "ok": True,
                "matches": matches[:max_results],
                "total_found": len(matches),
                "cached": False
            }
            try:
                _call_js("tm_matches_ready", result, jp_text, load_idx)
            except Exception:
                pass
        except Exception as e:
            print(f"[TM] Search error: {e}")
            try:
                _call_js("tm_matches_ready", {"ok": False, "message": str(e), "matches": []}, jp_text, load_idx)
            except Exception:
                pass

    t = threading.Thread(target=_run_search, daemon=True)
    t.start()

    # Return immediately so the caller (and the preview) isn't blocked.
    return {"ok": True, "matches": [], "pending": True}

@eel.expose
def tm_track_usage(entry_id: str):
    """Track TM entry usage."""
    tm, _, _ = _get_tm_components()
    success = tm.increment_match_count(entry_id)
    
    return {"ok": True, "success": success}

@eel.expose
def tm_test_ui_integration():
    """Test TM UI integration functions."""
    from src.translation_memory import TranslationMemory, FuzzyMatcher, AutoSubstitutor
    
    tm = TranslationMemory(cm)
    matcher = FuzzyMatcher(cm)
    substitutor = AutoSubstitutor(cm)
    
    # Add test entry
    test_entry = {
        "source": "テストメッセージ",
        "translation": "Test message",
        "context": {"file": "test.csv", "row": 1},
        "quality": "approved"
    }
    entry_id = tm.add_entry(test_entry)
    
    # Test find_matches
    matches = matcher.find_matches("テストメッセージ", tm.entries, threshold=0.5)
    
    # Test auto-substitution
    substituted = substitutor.apply_auto_substitution("テストメッセージ", test_entry)
    
    # Test track usage
    success = tm.increment_match_count(entry_id)
    
    # Cleanup
    tm.delete_entry(entry_id)
    
    return {
        "ok": True,
        "find_matches_count": len(matches),
        "find_matches_score": matches[0]["score"] if matches else 0,
        "substituted": substituted,
        "track_usage_success": success,
        "pass": len(matches) > 0 and matches[0]["score"] >= 0.9 and success
    }

@eel.expose
def tm_pretranslate_batch(items: list, threshold: float = 0.9, min_quality: str = "approved"):
    """Pre-translate batch of items using high-confidence TM matches."""
    tm, matcher, substitutor = _get_tm_components()
    
    results = []
    applied_count = 0
    
    for item in items:
        jp_text = item.get("jp", "")
        if not jp_text:
            results.append({
                "item_id": item.get("id"),
                "success": False,
                "reason": "No JP text"
            })
            continue
        
        # Find matches
        matches = matcher.find_matches(jp_text, tm.entries, threshold)
        
        # Filter by quality and find best match
        best_match = None
        for match in matches:
            if match["entry"].get("quality") == min_quality or min_quality == "any":
                if best_match is None or match["score"] > best_match["score"]:
                    best_match = match
        
        if best_match and best_match["score"] >= threshold:
            # Apply auto-substitution
            translation = substitutor.apply_auto_substitution(jp_text, best_match["entry"])
            
            results.append({
                "item_id": item.get("id"),
                "success": True,
                "translation": translation,
                "score": best_match["score"],
                "match_type": best_match["match_type"]
            })
            applied_count += 1
            
            # Track usage
            tm.increment_match_count(best_match["entry"]["id"])
        else:
            results.append({
                "item_id": item.get("id"),
                "success": False,
                "reason": "No high-confidence match"
            })
    
    return {
        "ok": True,
        "total": len(items),
        "applied": applied_count,
        "results": results
    }

@eel.expose
def _pretranslate_batch_run(items: list, tm_threshold: float = None, tm_min_quality: str = None, skip_pretranslated: bool = True):
    """
    Worker: pre-translate batch using TM, OpenRouter, and DeepL fallback.

    Order of operations:
    1. Translation Memory (high-confidence matches)
    2. OpenRouter AI (if key configured and enabled)
    3. DeepL (fallback if no OpenRouter key or disabled)

    All pre-translated entries are marked as 'pre-translated' (not 'approved').

    Runs in a background thread so progress callbacks can stream to the frontend
    while the (slow) API calls execute. See ``pretranslate_batch`` for the
    thread-spawning wrapper.

    Args:
        items: List of dicts with keys: id, jp, file_path, row_idx, speaker, entry_type
        tm_threshold: TM match threshold (uses config if not provided)
        tm_min_quality: Minimum TM quality to use (uses config if not provided)
        skip_pretranslated: If True, skip items whose entry is already in
            'pre-translated' status (re-run only new/unprocessed entries).
    """
    from src.translation_memory import TranslationMemory, FuzzyMatcher, AutoSubstitutor
    
    # Get settings from config or use defaults
    pretranslate_settings = cm.config.get("pretranslate_settings", {})
    tm_threshold = tm_threshold if tm_threshold is not None else pretranslate_settings.get("tm_threshold", 0.9)
    tm_min_quality = tm_min_quality if tm_min_quality is not None else pretranslate_settings.get("tm_quality", "approved")
    if _test_mode():
        skip_pretranslated = False
        print("[TEST MODE] skip_pretranslated forced off; TM bypassed for entries that already hold a translation")
        items = _test_mode_cap_items(items)
    enable_openrouter = pretranslate_settings.get("enable_openrouter", True)
    enable_deepl = pretranslate_settings.get("enable_deepl", True)
    
    print(f"[pretranslate_batch] Settings: tm_threshold={tm_threshold}, tm_min_quality={tm_min_quality}, enable_openrouter={enable_openrouter}, enable_deepl={enable_deepl}")

    tm = TranslationMemory(cm)
    matcher = FuzzyMatcher(cm.config.get("tm_settings", {}))
    substitutor = AutoSubstitutor(cm.config.get("tm_settings", {}))
    # Approved JP->EN pairs (by speaker / archetype) used as few-shot examples; built once per batch.
    try:
        example_index = vc.get_index(tm.entries, _speaker_archetype_map())
    except Exception as _e:
        print(f"[pretranslate_batch] Example index unavailable: {_e!a}")
        example_index = None
    
    openrouter_key = cm.get_key("openrouter_api_key") if enable_openrouter else None
    deepl_key = cm.get_key("deepl_api_key") if enable_deepl else None
    # Use the dedicated pre-translate model if set, else fall back to the chat model
    openrouter_model = cm.user_settings.get("pretranslate_openrouter_model") or cm.user_settings.get("selected_openrouter_model", "openrouter/auto")
    deepl_target_lang = cm.config.get("deepl_target_lang", "EN-US")
    
    print(f"[pretranslate_batch] API keys: openrouter={'configured' if openrouter_key else 'none'}, deepl={'configured' if deepl_key else 'none'}")
    
    # Rate limiting for API calls
    import time
    last_openrouter_call = 0
    last_deepl_call = 0
    OPENROUTER_RATE_LIMIT = 5.0  # seconds between calls (more reasonable)
    DEEPL_RATE_LIMIT = 2.0        # seconds between calls (Free tier: 5/min, allows buffer)
    # Max attempts per item when an API call times out (free models are slow).
    # A timeout re-attempts the SAME item rather than skipping it; only a real
    # user cancel stops the whole batch.
    PRETRANSLATE_MAX_RETRIES = 3
    
    # Local cache for translations within this batch (avoids duplicate API calls for identical JP text)
    batch_translation_cache = {}
    
    results = []
    tm_applied = 0
    ai_applied = 0
    deepl_applied = 0
    
    global _pretranslate_cancel
    _pretranslate_cancel = False
    total_items = len(items)
    
    for idx, item in enumerate(items):
        if _pretranslate_cancel:
            print(f"[pretranslate_batch] Cancellation requested — stopping at {idx}/{total_items}")
            break
        item_id = item.get("id")
        jp_text = item.get("jp", "")
        file_path = item.get("file_path", "")

        # Skip entries already in 'pre-translated' status when requested.
        if skip_pretranslated and translation_manager.entries.get(item_id) and \
                translation_manager.entries[item_id].status == "pre-translated":
            print(f"[pretranslate_batch] Skipping already-pretranslated item {item_id}")
            results.append({"item_id": item_id, "success": True, "skipped": True, "reason": "already pre-translated"})
            continue

        # Emit progress to the frontend (best-effort; ignore if not listening)
        try:
            _call_js("updatePretranslateProgress", idx + 1, total_items, f"Processing item {item_id}…")
        except Exception:
            pass
        row_idx = item.get("row_idx", 0)
        speaker = item.get("speaker", "")
        entry_type = item.get("entry_type", "")
        
        print(f"[pretranslate_batch] Processing item {item_id}: jp_text='{jp_text[:50]}...'")
        
        if not jp_text:
            results.append({
                "item_id": item_id,
                "success": False,
                "reason": "No JP text"
            })
            print(f"[pretranslate_batch] Item {item_id}: skipped (no JP text)")
            continue
        
        translation = None
        source = None
        qa_flags = []
        
        # Step 1: Try Translation Memory (100% matches or element-only differences)
        # Pass the exact-match index so entries with a perfect TM hit resolve in
        # O(1) instead of scanning all 55k entries (≈29s each) via fuzzy search.
        if _should_bypass_tm(item, item_id, skip_pretranslated, pretranslate_settings):
            matches = []
            print(f"[pretranslate_batch] Item {item_id}: re-run of an already pre-translated entry; bypassing TM for a fresh AI translation")
        else:
            matches = matcher.find_matches(jp_text, tm.entries, tm_threshold, tm._exact_match_index)
        print(f"[pretranslate_batch] Item {item_id}: TM found {len(matches)} matches")
        
        best_match = None
        for match in matches:
            if match["entry"].get("quality") == tm_min_quality or tm_min_quality == "any":
                # Check if this is a 100% match OR differs only in non-translatable elements
                is_100_match = match["score"] >= 1.0
                
                # For auto-substitution: check if Japanese sources differ only in elements
                # Strip all non-translatable elements and compare the remaining text
                source_elements = substitutor.extract_elements(jp_text)
                tm_source_elements = substitutor.extract_elements(match["entry"]["source"])
                
                # Remove elements from both texts and compare
                import re
                # Remove placeholders, tags, numbers, entities
                element_pattern = r'\{[^}]+\}|<[^>]+>|\d+\.?\d*|&[a-z]+;'
                source_stripped = re.sub(element_pattern, '', jp_text)
                tm_source_stripped = re.sub(element_pattern, '', match["entry"]["source"])
                
                # Normalize whitespace (line breaks, tabs, multiple spaces -> single space)
                source_stripped = re.sub(r'\s+', ' ', source_stripped).strip()
                tm_source_stripped = re.sub(r'\s+', ' ', tm_source_stripped).strip()
                
                # If stripped text matches AND element counts match, difference is only in elements → safe for auto-substitution
                is_element_only_diff = (source_stripped == tm_source_stripped and 
                                       len(source_elements) == len(tm_source_elements) and 
                                       len(source_elements) > 0)
                
                print(f"[pretranslate_batch] Item {item_id}: Match score={match['score']:.3f}, is_100={is_100_match}, is_element_only={is_element_only_diff}, source_elements={len(source_elements)}, tm_elements={len(tm_source_elements)}")
                
                if is_100_match or is_element_only_diff:
                    if best_match is None or match["score"] > best_match["score"]:
                        best_match = match
        
        if best_match and best_match["score"] >= tm_threshold:
            translation = substitutor.apply_auto_substitution(jp_text, best_match["entry"])
            source = "tm"
            tm.increment_match_count(best_match["entry"]["id"])
            tm_applied += 1
            print(f"[pretranslate_batch] Item {item_id}: Using TM translation")
        
        # Step 2: Try OpenRouter AI (if no TM match and key configured)
        if translation is None and openrouter_key:
            # Check local batch cache first
            if jp_text in batch_translation_cache:
                cached_trans, cached_source = batch_translation_cache[jp_text]
                translation = cached_trans
                source = f"{cached_source}_batch_cached"
                print(f"[pretranslate_batch] Item {item_id}: Using batch-cached translation from {cached_source}")
            else:
                print(f"[pretranslate_batch] Item {item_id}: Trying OpenRouter AI")
                try:
                    sys_prompt = (cm.config.get("ai_prompt") or DEFAULT_AI_PROMPT)
                    # ONE voice block (archetype ai_notes + speaker note + approved TM examples),
                    # injected once. (Previously: raw archetype notes via the placeholder AND again
                    # appended at the end, with no style-only wrapper and no speaker note.)
                    voice_block = _voice_block_for(speaker, "", jp_text, example_index=example_index, sys_prompt=sys_prompt)
                    if "{character_voice_note}" in sys_prompt:
                        sys_prompt = sys_prompt.replace("{character_voice_note}", voice_block)
                    elif voice_block:
                        sys_prompt += f"\n\n{voice_block}"

                    # Add lore glossary terms from current JP text
                    _gloss_log, _gloss_n = [], 0
                    le = _get_lore_engine()
                    if le:
                        # Get relevant lore terms, tagged by vocabulary source so
                        # DD1-vocab (higher priority) and other_vocab (lower) are
                        # distinguished in the prompt.
                        relevant_terms = le.scan_text_with_source(jp_text)
                        if relevant_terms:
                            _jps = [t[0] for t in relevant_terms]
                            relevant_terms = [t for t in relevant_terms if not any(t[0] != o and t[0] in o for o in _jps)]
                        _gloss_n = len(relevant_terms or [])
                        _gloss_log = [f"{jp} -> {en}"[:70] for jp, en, src in (relevant_terms or [])][:12]
                        if relevant_terms:
                            dd1_terms = [(jp, en) for jp, en, src in relevant_terms if src == "dd1"]
                            other_terms = [(jp, en) for jp, en, src in relevant_terms if src == "other"]
                            lore_terms = [(jp, en) for jp, en, src in relevant_terms if src == "lore"]
                            sys_prompt += "\n\nGLOSSARY — use these renderings unless the surrounding context makes a different reading clearly more accurate:\n"
                            if dd1_terms:
                                sys_prompt += "\nDD1 VOCABULARY (preferred — use these when appropriate):\n"
                                for jp, en in dd1_terms:
                                    sys_prompt += f"- {jp} → {en}\n"
                            if other_terms:
                                sys_prompt += "\nOTHER VOCABULARY (lower priority — only if it fits naturally):\n"
                                for jp, en in other_terms:
                                    sys_prompt += f"- {jp} → {en}\n"
                            if lore_terms:
                                sys_prompt += "\nLORE TERMS:\n"
                                for jp, en in lore_terms:
                                    sys_prompt += f"- {jp} → {en}\n"
                            print(f"[pretranslate_batch] Item {item_id}: Added {len(relevant_terms)} glossary terms (dd1={len(dd1_terms)}, other={len(other_terms)}, lore={len(lore_terms)})")

                    # Tie output language to the active settings language
                    sys_prompt += _target_language_instruction()
                    
                    cache_key = f"{openrouter_model}::{hashlib.sha1(sys_prompt.encode('utf-8')).hexdigest()[:8]}::{jp_text}"
                    # When skip_pretranslated is False the user explicitly wants a
                    # fresh translation, so bypass the persistent cache (which only
                    # stores one translation per source) and let the API produce a
                    # new one — that becomes a new history entry instead of
                    # re-surfacing the same cached string.
                    cached = None if not skip_pretranslated else cm.get_cached("openrouter", cache_key)
                    if cached and vc.is_bad_reply(cached):
                        cached = None  # never reuse a cached junk reply
                    if cached:
                        translation = cached
                        source = "openrouter_cached"
                        # Store in batch cache for reuse
                        batch_translation_cache[jp_text] = (translation, source)
                        print(f"[pretranslate_batch] Item {item_id}: Using persistent cached OpenRouter translation")
                    else:
                        # Reset translation for this attempt
                        translation = None
                        source = None
                        
                        # Rate limiting: wait if needed (cancel-aware, in small steps)
                        current_time = time.time()
                        time_since_openrouter = current_time - last_openrouter_call
                        if time_since_openrouter < OPENROUTER_RATE_LIMIT:
                            sleep_time = OPENROUTER_RATE_LIMIT - time_since_openrouter
                            print(f"[pretranslate_batch] Rate limiting OpenRouter: waiting {sleep_time:.1f}s")
                            while sleep_time > 0 and not _pretranslate_cancel:
                                time.sleep(min(0.25, sleep_time))
                                sleep_time -= 0.25
                        if _pretranslate_cancel:
                            print(f"[pretranslate_batch] Cancellation requested during OpenRouter wait — stopping at {idx}/{total_items}")
                            break

                        print(f"[pretranslate_batch] Item {item_id}: Calling OpenRouter API with model {openrouter_model}")
                        last_openrouter_call = time.time()
                        user_msg = f"Translate this to English.\nSpeaker: {speaker or 'Unknown'}\nEntry type: {entry_type or 'unspecified'}\n\nSource text:\n{jp_text}"
                        _dump_ai_request("batch", [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}])
                        print(f"[pretranslate_batch] Item {item_id}: voice {_voice_summary(voice_block, speaker)}")
                        _ai_ctx = dict(item_id=item_id, speaker=speaker, archetype=_speaker_archetype_map().get(speaker, ""), model=openrouter_model, jp=jp_text, voice_chars=len(voice_block), examples=_voice_example_count(voice_block), glossary=_gloss_log, glossary_n=_gloss_n)
                        # Retry loop: a per-call timeout ("Cancelled (timeout)")
                        # means the free model was just slow — re-attempt the
                        # SAME item rather than skipping it. Only a REAL user
                        # cancel ("Cancelled") stops the whole batch.
                        openrouter_attempts = 0
                        while openrouter_attempts < PRETRANSLATE_MAX_RETRIES:
                            openrouter_attempts += 1
                            res = _cancelable_api_call(
                                lambda: OpenRouterClient(openrouter_key).chat(
                                    [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
                                    model=openrouter_model
                                ),
                                timeout=120,
                            )
                            if res.get("error") == "Cancelled":
                                print(f"[pretranslate_batch] Cancellation requested during OpenRouter call — stopping at {idx}/{total_items}")
                                break
                            if res.get("error", "").startswith("Cancelled (timeout)"):
                                if openrouter_attempts < PRETRANSLATE_MAX_RETRIES:
                                    print(f"[pretranslate_batch] OpenRouter call timed out for {item_id} (free model slow) — retry {openrouter_attempts}/{PRETRANSLATE_MAX_RETRIES}")
                                    continue
                                _ai_log("batch", outcome="timeout", error=f"no reply within 120 s on all {PRETRANSLATE_MAX_RETRIES} attempts", attempts=openrouter_attempts, **_ai_ctx)
                                print(f"[pretranslate_batch] OpenRouter call timed out for {item_id} after {PRETRANSLATE_MAX_RETRIES} retries — skipping item")
                                break
                            if "text" in res:
                                translation = vc.clean_reply(res["text"], jp_text)
                                # QA: early-modern ban + punctuation the source does not support.
                                # One corrective retry (as a follow-up turn); keep the result either way.
                                first_translation = translation
                                qa_flags, qa_notes = _review_reply(translation, jp_text, speaker, check_punct=True)
                                if qa_notes and not _pretranslate_cancel:
                                    print(f"[pretranslate_batch] Item {item_id}: QA flags {qa_flags} (speaker {speaker!a}): {translation[:80]!a}")
                                    wait = OPENROUTER_RATE_LIMIT - (time.time() - last_openrouter_call)
                                    while wait > 0 and not _pretranslate_cancel:
                                        time.sleep(min(0.25, wait))
                                        wait -= 0.25
                                    fb_msgs = _feedback_messages(
                                        [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
                                        translation, qa_notes)
                                    last_openrouter_call = time.time()
                                    res2 = _cancelable_api_call(
                                        lambda: OpenRouterClient(openrouter_key).chat(fb_msgs, model=openrouter_model),
                                        timeout=120,
                                    )
                                    if "text" in res2 and not vc.is_bad_reply(res2["text"]):
                                        translation = vc.clean_reply(res2["text"], jp_text)
                                        qa_flags, _ = _review_reply(translation, jp_text, speaker, check_punct=True)
                                print(f"[pretranslate_batch] Item {item_id}: QA {('flags ' + str(qa_flags)) if qa_flags else 'clean'}")
                                if vc.is_bad_reply(translation):
                                    print(f"[pretranslate_batch] Item {item_id}: unusable reply {translation[:40]!a}; not saved")
                                    _ai_log("batch", outcome="unusable", error="unusable reply after QA", output=first_translation, elapsed=res.get("elapsed"), attempts=openrouter_attempts, **_ai_ctx)
                                    translation = None
                                    break
                                _ai_log("batch", outcome="ok", output=translation, first_output=first_translation, qa_flags=qa_flags, retried=bool(qa_notes), model_used=res.get("model"), elapsed=res.get("elapsed"), attempts=openrouter_attempts, **_ai_ctx)
                                cm.set_cached("openrouter", cache_key, translation)
                                source = "openrouter"
                                # Store in batch cache for reuse
                                batch_translation_cache[jp_text] = (translation, source)
                                print(f"[pretranslate_batch] Item {item_id}: OpenRouter translation successful")
                                break
                            else:
                                error = res.get('error', 'Unknown error')
                                _ai_log("batch", outcome="error", error=error, raw=res.get("raw"), elapsed=res.get("elapsed"), attempts=openrouter_attempts, **_ai_ctx)
                                if 'rate limit' in error.lower() or '429' in error:
                                    print(f"[pretranslate_batch] OpenRouter rate limit hit for {item_id}: {error}")
                                    # Increase delay for next call
                                    last_openrouter_call = time.time() + 30  # Add 30s penalty
                                else:
                                    print(f"[pretranslate_batch] OpenRouter error for {item_id}: {error}")
                                break
                        # If the user cancelled mid-call, stop the whole batch
                        # (don't fall through to the DeepL fallback).
                        if _pretranslate_cancel:
                            print(f"[pretranslate_batch] Cancellation requested — stopping at {idx}/{total_items}")
                            break
                except Exception as e:
                    print(f"[pretranslate_batch] OpenRouter exception for {item_id}: {e}")
        
        # TEST MODE re-translates entries that ALREADY hold text. If the AI fails, falling back to DeepL would silently
        # overwrite that text with machine output, so test mode leaves the item untouched instead.
        if translation is None and deepl_key and _test_mode():
            print(f"[TEST MODE] Item {item_id}: the AI gave no usable reply; NOT falling back to DeepL (existing text is left untouched)")
        # Step 3: Fallback to DeepL (if no translation yet and key configured)
        if translation is None and deepl_key and not _test_mode():
            # Check local batch cache first
            if jp_text in batch_translation_cache:
                cached_trans, cached_source = batch_translation_cache[jp_text]
                translation = cached_trans
                source = f"{cached_source}_batch_cached"
                print(f"[pretranslate_batch] Item {item_id}: Using batch-cached translation from {cached_source}")
            else:
                # Rate limiting: wait if needed (cancel-aware, in small steps)
                current_time = time.time()
                time_since_deepl = current_time - last_deepl_call
                if time_since_deepl < DEEPL_RATE_LIMIT:
                    sleep_time = DEEPL_RATE_LIMIT - time_since_deepl
                    print(f"[pretranslate_batch] Rate limiting DeepL: waiting {sleep_time:.1f}s")
                    while sleep_time > 0 and not _pretranslate_cancel:
                        time.sleep(min(0.25, sleep_time))
                        sleep_time -= 0.25
                if _pretranslate_cancel:
                    print(f"[pretranslate_batch] Cancellation requested during DeepL wait — stopping at {idx}/{total_items}")
                    break

                print(f"[pretranslate_batch] Item {item_id}: Trying DeepL fallback")
                try:
                    # Bypass persistent cache when a fresh translation is requested
                    # (skip_pretranslated False) so a new history entry is created.
                    cached = None if not skip_pretranslated else cm.get_cached("deepl", jp_text)
                    if cached:
                        translation = cached
                        source = "deepl_cached"
                        # Store in batch cache for reuse
                        batch_translation_cache[jp_text] = (translation, source)
                        print(f"[pretranslate_batch] Item {item_id}: Using persistent cached DeepL translation")
                    else:
                        print(f"[pretranslate_batch] Item {item_id}: Calling DeepL API with target lang {deepl_target_lang}")
                        last_deepl_call = time.time()
                        # Retry loop: same semantics as OpenRouter — a timeout
                        # means the call was slow, so re-attempt the SAME item
                        # instead of skipping it. Real user cancel stops batch.
                        deepl_attempts = 0
                        while deepl_attempts < PRETRANSLATE_MAX_RETRIES:
                            deepl_attempts += 1
                            res = _cancelable_api_call(
                                lambda: DeepLClient(deepl_key).translate(jp_text, target_lang=deepl_target_lang),
                                timeout=120,
                            )
                            if res.get("error") == "Cancelled":
                                print(f"[pretranslate_batch] Cancellation requested during DeepL call — stopping at {idx}/{total_items}")
                                break
                            if res.get("error", "").startswith("Cancelled (timeout)"):
                                if deepl_attempts < PRETRANSLATE_MAX_RETRIES:
                                    print(f"[pretranslate_batch] DeepL call timed out for {item_id} — retry {deepl_attempts}/{PRETRANSLATE_MAX_RETRIES}")
                                    continue
                                print(f"[pretranslate_batch] DeepL call timed out for {item_id} after {PRETRANSLATE_MAX_RETRIES} retries — skipping item")
                                break
                            if "text" in res:
                                translation = res["text"]
                                cm.set_cached("deepl", jp_text, translation)
                                source = "deepl"
                                # Store in batch cache for reuse
                                batch_translation_cache[jp_text] = (translation, source)
                                print(f"[pretranslate_batch] Item {item_id}: DeepL translation successful")
                                break
                            else:
                                error = res.get('error', 'Unknown error')
                                if 'rate limit' in error.lower() or '429' in error:
                                    print(f"[pretranslate_batch] DeepL rate limit hit for {item_id}: {error}")
                                    # Increase delay for next call
                                    last_deepl_call = time.time() + 60  # Add 60s penalty
                                else:
                                    print(f"[pretranslate_batch] DeepL error for {item_id}: {error}")
                                break
                        if _pretranslate_cancel:
                            print(f"[pretranslate_batch] Cancellation requested — stopping at {idx}/{total_items}")
                            break
                except Exception as e:
                    print(f"[pretranslate_batch] DeepL exception for {item_id}: {e}")
        
        # Save translation if successful
        if translation:
            try:
                print(f"[pretranslate_batch] Item {item_id}: Saving translation with source={source}, status=pre-translated")
                translation_manager.submit_translation(
                    entry_id=item_id,
                    source_text=jp_text,
                    translated_text=translation,
                    translator="pretranslate",
                    file_path=file_path,
                    row_index=row_idx,
                    speaker=speaker,
                    entry_type=entry_type,
                    status="pre-translated",
                    source=source
                )
                
                if source.startswith("tm"):
                    tm_applied += 1
                elif source.startswith("openrouter"):
                    ai_applied += 1
                elif source.startswith("deepl"):
                    deepl_applied += 1
                
                results.append({
                    "item_id": item_id,
                    "success": True,
                    "translation": translation,
                    "source": source,
                    "qa_flags": qa_flags
                })
                print(f"[pretranslate_batch] Item {item_id}: Translation saved successfully")
            except Exception as e:
                print(f"[pretranslate_batch] Error saving translation for {item_id}: {e}")
                results.append({
                    "item_id": item_id,
                    "success": False,
                    "reason": f"Save error: {str(e)}"
                })
        else:
            print(f"[pretranslate_batch] Item {item_id}: No translation source available")
            results.append({
                "item_id": item_id,
                "success": False,
                "reason": "No translation source available"
            })
    
    print(f"[pretranslate_batch] Complete: total={len(items)}, tm={tm_applied}, ai={ai_applied}, deepl={deepl_applied}")
    try:
        _call_js("updatePretranslateProgress", len(results), total_items, "Pre-translation complete")
    except Exception:
        pass
    return {
        "ok": True,
        "total": len(items),
        "processed": len(results),
        "cancelled": _pretranslate_cancel,
        "tm_applied": tm_applied,
        "ai_applied": ai_applied,
        "deepl_applied": deepl_applied,
        "results": results
    }


@eel.expose
def pretranslate_batch(items: list, tm_threshold: float = None, tm_min_quality: str = None, skip_pretranslated: bool = True):
    """
    Threaded wrapper around ``_pretranslate_batch_run``.

    Eel processes each exposed call on a single message thread. If we ran the
    (slow, API-calling) pipeline inline, that thread would be blocked and could
    not stream ``updatePretranslateProgress`` callbacks back to the frontend —
    the progress window would freeze at 0/0. So we spawn a background thread and
    return immediately, letting the worker emit progress as it goes.
    """
    global _pretranslate_cancel
    _pretranslate_cancel = False
    threading.Thread(
        target=_pretranslate_batch_run,
        args=(items, tm_threshold, tm_min_quality, skip_pretranslated),
        daemon=True,
    ).start()
    return {"ok": True, "started": True, "total": len(items) if items else 0}


@eel.expose
def pretranslate_by_keys(tm_threshold: float = None, tm_min_quality: str = None, skip_pretranslated: bool = True):
    """
    Pre-translate by scanning WATCHED_FOLDERS and filtering CSV rows by the
    ENTRY_KEYS (triggers) the user entered — exactly like the batch scan.

    Only untranslated rows (empty column 3) that match a trigger are processed.
    Delegates the actual TM → OpenRouter → DeepL work to ``pretranslate_batch``.
    If ``skip_pretranslated`` is True, rows whose entry is already in
    'pre-translated' status are excluded.
    """
    folders = cm.user_settings.get("folders", []) or []
    triggers = cm.user_settings.get("triggers", []) or []
    if not folders:
        return {"ok": False, "error": "No WATCHED_FOLDERS configured."}
    if not triggers:
        return {"ok": False, "error": "No ENTRY_KEYS (triggers) configured."}

    if _test_mode():
        skip_pretranslated = False  # re-process rows that already have English
    print(f"[pretranslate_by_keys] Scanning {len(folders)} folder(s) with {len(triggers)} trigger(s)")

    import csv as _csv
    items = []
    seen = set()
    for folder in folders:
        if not os.path.isdir(folder):
            print(f"[pretranslate_by_keys] Skipping missing folder: {folder}")
            continue
        for root, _dirs, files in os.walk(folder):
            for name in files:
                if not name.endswith(".csv"):
                    continue
                f_path = os.path.join(root, name)
                try:
                    _raw, _dialect, rows = _read_csv_cached(f_path)
                except Exception as e:
                    print(f"[pretranslate_by_keys] Failed to read {f_path}: {e}")
                    continue
                for r_idx, row in enumerate(rows):
                    if len(row) <= 3:
                        continue
                    # Trigger filter (same logic as batch scan)
                    if not row_matches_triggers(row, triggers):
                        continue
                    jp_text = row[CSV_COL_JP] if len(row) > CSV_COL_JP else ""
                    en_text = row[CSV_COL_EN] if len(row) > CSV_COL_EN else ""
                    if not jp_text:
                        continue  # no source text
                    # When skip_pretranslated is True, skip rows that already have
                    # an English translation. When False, re-process them anyway so
                    # the AI/DeepL can produce a fresh translation.
                    if skip_pretranslated and en_text and en_text.strip():
                        continue  # already translated and skipping requested
                    # Build a stable id from file + row so re-runs don't duplicate
                    item_id = f"{os.path.relpath(f_path, folder)}::{r_idx}"
                    if item_id in seen:
                        continue
                    seen.add(item_id)
                    items.append({
                        "id": item_id,
                        "jp": jp_text,
                        "en": en_text,
                        "file_path": f_path,
                        "row_idx": r_idx,
                        "speaker": row[CSV_COL_SPEAKER].strip() if len(row) > CSV_COL_SPEAKER else "",
                        "entry_type": row[CSV_COL_ENTRY_TYPE].strip() if len(row) > CSV_COL_ENTRY_TYPE else "",
                    })

    print(f"[pretranslate_by_keys] Found {len(items)} untranslated trigger-matched rows")

    # Queue the matched items into the editor's review queue (like batch scan /
    # load_csv_for_translation does) so the pre-translated entries show up there.
    global review_items, current_review_idx, review_queues
    review_items = []
    current_review_idx = 0
    # Clear stale batch-derived queues so old scan results don't linger
    for q in review_queues.values():
        q.clear()
    _save_review_queues()
    for it in items:
        f_path = it["file_path"]
        r_idx = it["row_idx"]
        review_items.append({
            "id": it["id"],
            "speaker": it["speaker"] or "Unknown",
            "jp": it["jp"],
            "en": "",  # will be filled once pre-translation runs
            "category": it["entry_type"] or "MANUAL",
            "entry_type": it["entry_type"] or "MANUAL",
            "path": f_path,
            "row": r_idx,
        })
    _save_review_items()
    cm.user_settings["review_items_source"] = "pretranslate"
    cm.save_user_settings()
    print(f"[pretranslate_by_keys] Queued {len(review_items)} items into the editor review queue")

    if not items:
        # No items matched — emit the completion progress so the frontend's
        # waitForPretranslateDone() resolver fires (otherwise it hangs forever,
        # and cancel can't help because no worker thread was started).
        try:
            _call_js("updatePretranslateProgress", 0, 0, "Pre-translation complete")
        except Exception:
            pass
        return {"ok": True, "total": 0, "processed": 0, "tm_applied": 0, "ai_applied": 0, "deepl_applied": 0, "results": []}

    return pretranslate_batch(items, tm_threshold=tm_threshold, tm_min_quality=tm_min_quality, skip_pretranslated=skip_pretranslated)


@eel.expose
def cancel_pretranslate():
    """Signal the running pre-translate batch to stop after the current item."""
    global _pretranslate_cancel
    _pretranslate_cancel = True
    print("[cancel_pretranslate] Cancellation requested")
    return {"ok": True}

@eel.expose
def tm_test_pretranslate_batch():
    """Test pre-translation batch feature."""
    from src.translation_memory import TranslationMemory
    
    tm = TranslationMemory(cm)
    
    # Add test entries
    test_entries = [
        {"source": "こんにちは", "translation": "Hello", "context": {}, "quality": "approved"},
        {"source": "さようなら", "translation": "Goodbye", "context": {}, "quality": "approved"},
        {"source": "ありがとう", "translation": "Thank you", "context": {}, "quality": "draft"}
    ]
    
    entry_ids = []
    for entry in test_entries:
        entry_ids.append(tm.add_entry(entry))
    
    # Test batch pre-translation
    items = [
        {"id": "1", "jp": "こんにちは"},
        {"id": "2", "jp": "さようなら"},
        {"id": "3", "jp": "ありがとう"},
        {"id": "4", "jp": "おはよう"}  # No match
    ]
    
    result = tm_pretranslate_batch(items, threshold=0.9, min_quality="approved")
    
    # Cleanup
    for entry_id in entry_ids:
        tm.delete_entry(entry_id)
    
    return {
        "ok": True,
        "total": result["total"],
        "applied": result["applied"],
        "pass": result["applied"] == 2  # Only approved entries should match
    }

@eel.expose
def tm_get_available_languages():
    """Get list of available languages for cross-language TM."""
    from src.translation_memory import CrossLanguageTM
    
    cross_tm = CrossLanguageTM(cm)
    languages = cross_tm.get_available_languages()
    
    return {"ok": True, "languages": languages}

@eel.expose
def tm_find_cross_language_matches(jp_text: str, target_language: str, threshold: float = 0.7):
    """Find matches from another language's TM."""
    from src.translation_memory import CrossLanguageTM, AutoSubstitutor
    
    cross_tm = CrossLanguageTM(cm)
    substitutor = AutoSubstitutor(cm)
    
    matches = cross_tm.find_cross_language_matches(jp_text, cm.language, target_language, threshold)
    
    # Apply auto-substitution to matches
    for match in matches:
        substituted = substitutor.apply_auto_substitution(jp_text, match["entry"])
        match["substituted_translation"] = substituted
    
    return {
        "ok": True,
        "matches": matches,
        "total_found": len(matches)
    }

@eel.expose
def tm_share_translation(entry_id: str, target_language: str):
    """Share a translation entry to another language's TM."""
    from src.translation_memory import CrossLanguageTM
    
    cross_tm = CrossLanguageTM(cm)
    success = cross_tm.share_translation(entry_id, target_language)
    
    return {"ok": True, "success": success}

@eel.expose
def tm_test_cross_language():
    """Test cross-language TM sharing."""
    from src.translation_memory import CrossLanguageTM, TranslationMemory
    
    cross_tm = CrossLanguageTM(cm)
    tm = TranslationMemory(cm)
    
    # Get available languages
    languages = cross_tm.get_available_languages()
    
    # Add test entry to current TM
    test_entry = {
        "source": "テスト",
        "translation": "Test",
        "context": {},
        "quality": "approved"
    }
    entry_id = tm.add_entry(test_entry)
    
    # Test cross-language find (use current language as target for test)
    matches = cross_tm.find_cross_language_matches("テスト", cm.language, cm.language, threshold=0.5)
    
    # Cleanup
    tm.delete_entry(entry_id)
    
    return {
        "ok": True,
        "available_languages": languages,
        "matches_found": len(matches),
        "pass": len(matches) > 0
    }

@eel.expose
def tm_get_statistics():
    """Get TM statistics."""
    from src.translation_memory import TMManager
    
    manager = TMManager(cm)
    stats = manager.get_statistics()
    
    return {"ok": True, "statistics": stats}

@eel.expose
def tm_get_all_entries(filters: dict = None):
    """Get all TM entries with optional filtering."""
    from src.translation_memory import TMManager
    
    manager = TMManager(cm)
    entries = manager.get_all_entries(filters)
    
    return {"ok": True, "entries": entries, "total": len(entries)}

@eel.expose
def tm_export_tm(filepath: str, format: str = "json"):
    """Export TM to file."""
    from src.translation_memory import TMManager
    
    manager = TMManager(cm)
    success = manager.export_tm(filepath, format)
    
    return {"ok": True, "success": success}

@eel.expose
def tm_import_tm(filepath: str, format: str = "json", merge: bool = True):
    """Import TM from file."""
    from src.translation_memory import TMManager
    
    manager = TMManager(cm)
    result = manager.import_tm(filepath, format, merge)
    
    return {"ok": True, **result}

@eel.expose
def tm_test_management():
    """Test TM management tools."""
    from src.translation_memory import TMManager, TranslationMemory
    import tempfile
    import os
    
    tm = TranslationMemory(cm)
    manager = TMManager(cm)
    
    # Add test entries
    test_entries = [
        {"source": "テスト1", "translation": "Test 1", "context": {}, "quality": "approved"},
        {"source": "テスト2", "translation": "Test 2", "context": {}, "quality": "draft"}
    ]
    
    entry_ids = []
    for entry in test_entries:
        entry_ids.append(tm.add_entry(entry))
    
    # Test get_statistics
    stats = manager.get_statistics()
    
    # Test get_all_entries
    entries = manager.get_all_entries({"quality": "approved"})
    
    # Test export
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        export_path = f.name
    
    export_success = manager.export_tm(export_path, "json")
    
    # Test import
    # Clear TM first
    for entry_id in entry_ids:
        tm.delete_entry(entry_id)
    
    import_result = manager.import_tm(export_path, "json", merge=False)
    
    # Cleanup
    os.unlink(export_path)
    
    # Clear test entries
    for entry in tm.entries:
        tm.delete_entry(entry["id"])
    
    return {
        "ok": True,
        "stats_total": stats["total_entries"],
        "filtered_count": len(entries),
        "export_success": export_success,
        "import_success": import_result["success"],
        "imported": import_result["imported"],
        "pass": stats["total_entries"] >= 2 and len(entries) == 1 and export_success and import_result["success"]
    }

@eel.expose
def run_tests(category=None, verbose=False, coverage=False):
    """Run pytest tests and return results."""
    import subprocess
    import sys

    # Set TEST_MODE
    global TEST_MODE
    TEST_MODE = True

    # Build pytest command
    cmd = [sys.executable, "run_tests.py"]
    if category:
        cmd.extend(["--category", category])
    if verbose:
        cmd.append("-v")
    if coverage:
        cmd.append("--coverage")

    try:
        result = subprocess.run(cmd, cwd=os.path.dirname(os.path.abspath(__file__)),
                               capture_output=True, text=True, timeout=60)
        return {
            "ok": True,
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error": "Tests timed out after 60 seconds"
        }
    except Exception as e:
        return {
            "ok": False,
            "error": str(e)
        }
    finally:
        TEST_MODE = False


if __name__ == '__main__':
    import argparse

    # Check for --run-tests flag
    if "--run-tests" in sys.argv:
        parser = argparse.ArgumentParser()
        parser.add_argument("--run-tests", action="store_true")
        parser.add_argument("--category", help="Test category to run")
        parser.add_argument("-v", "--verbose", action="store_true")
        parser.add_argument("--coverage", action="store_true")
        args = parser.parse_args()

        # Run tests directly
        import subprocess
        cmd = [sys.executable, "run_tests.py"]
        if args.category:
            cmd.extend(["--category", args.category])
        if args.verbose:
            cmd.append("-v")
        if args.coverage:
            cmd.append("--coverage")

        result = subprocess.run(cmd, cwd=os.path.dirname(os.path.abspath(__file__)))
        sys.exit(result.returncode)

    try:
        print("[MAIN] Initializing application...")
        if _test_mode():
            print("[TEST MODE] ACTIVE: pre-translate re-runs fresh over existing entries, bypasses the TM for them, "
                  "and GitHub pushes are " + ("ALLOWED" if not _sync_blocked() else "BLOCKED"))
        success = main()
        if not success:
            print("[MAIN] Application failed to start")
            sys.exit(1)
    except (SystemExit, KeyboardInterrupt):
        print("[MAIN] Application interrupted by user")
        sys.exit(0)
    except Exception as e:
        print(f"[MAIN] Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    finally:
        print("[MAIN] Application cleanup completed")
        sys.stdout.flush()
