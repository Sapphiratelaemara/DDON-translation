# DDON Dialogue Editor - Project Architecture

## Overview

The DDON Dialogue Editor is a desktop application for translating and editing Japanese game dialogue to English. It provides a comprehensive suite of tools including batch scanning, translation assistance, glossary lookup, lore context integration, and AI-powered suggestions.

**Technology Stack:**
- **Backend**: Python 3.x
- **Frontend**: HTML/CSS/JavaScript (Vanilla)
- **Desktop Bridge**: Eel (Python-JavaScript IPC)
- **External APIs**: DeepL (translation), OpenRouter (AI chat)
- **Optional glossing**: Janome (Japanese tokenization), Jamdict (Japanese-English dictionary and local database)

## Architecture Pattern

The application follows a **client-server architecture** where:
- **Python backend** acts as the server, handling business logic, file I/O, and external API calls
- **Web frontend** acts as the client, providing the user interface
- **Eel framework** enables bidirectional communication between Python and JavaScript

```
┌―――――――――――――――――――――――――――――――――――――――――――――――――――――――――――――┐
│                    Web Frontend (Browser)                    │
│  ┌――――――――――┐  ┌――――――――――┐  ┌――――――――――┐  ┌――――――――――┐  │
│  │ HTML UI  │  │   CSS    │  │   JS     │  │  Eel.js  │  │
│  └――――――――――┘  └――――――――――┘  └――――――――――┘  └――――――――――┘  │
└――――――――――――――――――――――――――┬――――――――――――――――――――――――――――――――――┘
                           │ Eel IPC
                           │ (WebSocket/HTTP)
┌――――――――――――――――――――――――――┴――――――――――――――――――――――――――――――――┐
│                    Python Backend                            │
│  ┌――――――――――――――――――――――――――――――――――――――――――――――――――――――┐  │
│  │              main.py (Entry Point)                    │  │
│  │  - Eel initialization                                 │  │
│  │  - Route definitions (@eel.expose)                   │  │
│  │  - Global state management                           │  │
│  └――――――――――――――――――――――――――――――――――――――――――――――――――――――┘  │
│  ┌――――――――――┐  ┌――――――――――┐  ┌――――――――――┐  ┌――――――――――┐  │
│  │ Config   │  │  API     │  │  Lore    │  │  Gloss   │  │
│  │ Manager  │  │  Handler  │  │  Engine   │  │  Engine  │  │
│  │(src/)    │  │(src/)    │  │(src/)    │  │(src/)    │  │
│  └――――――――――┘  └――――――――――┘  └――――――――――┘  └――――――――――┘  │
│  ┌――――――――――┐  ┌――――――――――┐  ┌――――――――――┐  ┌――――――――――┐  │
│  │ Trans    │  │  Batch   │  │  File    │  │  Search  │  │
│  │ Engine   │  │  Runner  │  │  Utils   │  │  UI      │  │
│  │(src/)    │  │(src/)    │  │(src/)    │  │          │  │
│  └――――――――――┘  └――――――――――┘  └――――――――――┘  └――――――――――┘  │
│  ┌――――――――――┐  ┌――――――――――┐  ┌――――――――――┐  ┌――――――――――┐  │
│  │ Trans    │  │  Prefetch│  │  Trans   │  │  GitHub  │  │
│  │ Memory   │  │  Manager │  │  Manager │  │  Sync    │  │
│  │(src/)    │  │(src/)    │  │(src/)    │  │(src/)    │  │
│  └――――――――――┘  └――――――――――┘  └――――――――――┘  └――――――――――┘  │
└―――――――――――――――――――――――――――――――――――――――――――――――――――――――――――――┘
                           │
                           │ File I/O
                           ▼
                    ┌――――――――――――――┐
                    │  CSV Files   │
                    │  Glossary    │
                    │  Config JSON │
                    │  Translation │
                    │  Data        │
                    └――――――――――――――┘
```

## Directory Structure

```
Dialogue Editor/
├── main.py                  # Application entry point, Eel routes, and shared state
├── run_test_mode.py         # Test-mode launcher
├── count_chars.py           # Character-count utility
├── requirements.txt         # Python package requirements
├── ARCHITECTURE.md          # This architecture guide
├── USER_GUIDE.html          # End-user manual
├── src/
│   ├── config_manager.py    # Per-language config and local settings
│   ├── github_sync.py       # GitHub-backed shared-data synchronization
│   ├── translation_manager.py # Per-source-file translation records and logs
│   ├── translation_memory.py # TM matching, substitution, and cross-language features
│   ├── translator_engine.py # Text wrapping and translation processing
│   ├── batch_runner.py      # Batch scan worker
│   ├── file_utils.py        # CSV discovery, reading, and trigger matching
│   ├── api_handler.py       # DeepL and OpenRouter clients
│   ├── lore_engine.py       # Glossary, archetypes, vocabulary, and anachronisms
│   ├── gloss_engine.py      # Optional Janome/Jamdict gloss lookup
│   ├── prefetch_manager.py  # Local prefetch cache
│   ├── voice_context.py     # Voice profiles and translation examples
│   ├── source_validator.py  # Source validation
│   ├── integrity_checker.py # Translation-data integrity checks
│   ├── conflict_resolver.py # Conflict-resolution support
│   ├── ai_log.py            # AI request log helpers
│   ├── lore_data.py         # Default lore and vocabulary data
│   └── check_keys.py        # API-key check utility
├── config/<lang>/
│   ├── formatter_config.json, user_settings.json, memory.json
│   ├── glossary.csv, archetypes.json, vocabulary and split config JSON
│   ├── translation_memory.json
│   ├── translation_data/<source-file>/ # Local status/log records
│   └── cache and review-queue files   # Local-only runtime data
├── web/                     # Eel-hosted single-page web interface
│   ├── index.html
│   ├── app.js
│   └── style.css
├── assets/                  # Application assets
├── data/                    # Application data
└── deps/jamdict_data/       # Optional Jamdict database, downloaded on request
```

## Key Components

### 1. Entry Point (`main.py`)

**Responsibilities:**
- Dependency checking and auto-installation
- Eel framework initialization
- Route definition for Python-JavaScript communication
- Global state management (queues, caches, active editors)
- Lazy initialization of expensive components (LoreEngine, GlossEngine)

**Key Global State:**
```python
review_queues = {
    "tag":   defaultdict(list),   # Queue for tag-related issues
    "wall":  defaultdict(list),   # Queue for wall limit violations
    "dash":  defaultdict(list),   # Queue for dash issues
    "anach": defaultdict(list),   # Queue for anachronisms
}
review_items = []               # Current review queue
current_review_idx = 0          # Current item index
pending_csv_writes = {}         # Pending CSV write operations
_csv_cache = {}                 # CSV read cache
active_editors = []            # Legacy in-memory editor-session registry; not wired to the frontend
```

**Eel Routes:**
Functions decorated with `@eel.expose` are callable from JavaScript:

**Dashboard & Stats:**
- `get_dashboard_data()` - Dashboard statistics
- `calculate_project_stats()` - Calculate project-wide statistics

**Configuration Management:**
- `get_full_config()` - Complete configuration
- `save_config_field()` - Save single config field
- `switch_language()` - Switch to different language
- `create_language()` - Create new language configuration
- `get_available_languages()` - Get list of available languages
- `update_config_dict()` - Update dictionary config values
- `update_config_list()` - Update list config values
- `update_map_setting()` - Update map/dict config setting
- `delete_map_setting()` - Delete map/dict config setting
- `add_list_item()` - Add item to list config
- `remove_list_item()` - Remove item from list config
- `update_list_item()` - Update item in list config

**Archetypes & Speakers:**
- `save_archetype()` - Save archetype metadata
- `save_archetype_data()` - Save archetype data
- `delete_archetype()` - Delete archetype
- `reset_archetypes_to_defaults()` - Reset archetypes to defaults
- `reload_archetypes_from_file()` - Reload archetypes from file
- `save_speaker_archetype()` - Save speaker archetype assignment
- `get_archetypes_list()` - Get available archetypes
- `get_speaker_archetype()` - Get archetype for speaker
- `get_speaker_note()` - Get note for speaker
- `get_speakers_list()` - Get list of speakers
- `get_archetype_options()` - Get archetype options
- `get_archetype_notes()` - Get archetype notes

**Folders & Triggers:**
- `pick_directory()` - Open directory picker dialog
- `pick_file()` - Open file picker dialog
- `add_folder()` - Add folder to watched folders
- `remove_folder()` - Remove folder from watched folders
- `add_trigger()` - Add entry trigger
- `remove_trigger()` - Remove entry trigger

**UI & Theme:**
- `get_theme_colors()` - Get current theme colors
- `toggle_dark_mode()` - Toggle dark/light theme
- `refresh_ui()` - Refresh UI state

**Editor Session Tracking (legacy):**
- `register_editor()` / `unregister_editor()` - Update an in-memory editor-session registry.
- `notify_active_editors()` - Return the registry count; it does not broadcast to browser sessions.
- The current web frontend does not call these routes.

**Log:**
- `clear_log()` - Clear log messages
- `add_log_message()` - Add message to log

**Testing & Validation:**
- `test_deepl()` - Test DeepL API key
- `test_openrouter()` - Test OpenRouter API key
- `fetch_models()` - Fetch available AI models
- `test_regex()` - Test regex pattern

**Text Processing:**
- `get_simulated_len()` - Calculate text length with tags
- `rewrap_text()` - Re-wrap text with current limits
- `get_standard_limit()` - Get standard character limit
- `get_wall_limit()` - Get wall text limit

**Presets & Profiles:**
- `get_all_presets()` - Get all limit presets
- `get_preview_profiles()` - Get preview profiles
- `save_preview_profile()` - Save preview profile
- `add_preview_type()` - Add preview type to profile
- `remove_preview_type()` - Remove preview type from profile

**Preview Images:**
- `generate_preview_image()` - Generate preview image

**Glossary & Lore:**
- `get_gloss()` - Glossary lookup
- `get_lore_context()` - Lore context lookup
- `scan_anachronisms()` - Scan text for anachronisms
- `get_definition()` - Get anachronism definition
- `prefetch_definitions()` - Prefetch anachronism definitions

**Translation & AI:**
- `get_deepl_suggestion()` - Get DeepL translation suggestion
- `send_ai_chat()` - Send AI chat message
- `get_entry_types_list()` - Get list of entry types

**Batch Scanning:**
- `start_batch_scan()` - Start batch scan with preset
- `is_batch_scan_complete()` - Check if batch scan complete

**Review Queue:**
- `get_queue_structure()` - Get review queue structure
- `get_items_for_category()` - Get items for category
- `get_all_items_in_queue()` - Get all items in review queue
- `get_next_review_item()` - Get next review item
- `clear_queue()` - Clear review queue
- `bulk_inject()` - Inject search results into review queue

**CSV Operations:**
- `flush_csv_writes()` - Flush pending CSV writes
- `apply_fix()` - Apply fix to item
- `load_csv_for_translation()` - Load CSV for translation

**Prefetching:**
- `start_prefetch()` - Start prefetch operation (local-only: TM, gloss, lore, adjacent context)
- `start_prefetch_all()` - Start prefetch for all items
- `get_prefetch_cache()` - Get prefetch cache entry
- `clear_prefetch_cache()` - Clear prefetch cache
- `fetch_deepl_batch()` - Batch fetch DeepL translations for current + next N entries
- `get_adjacent_context()` - Get adjacent context for item

**Gloss Cache:**
- `clear_gloss_cache()` - Clear gloss cache

**Translation Approval Workflow:**
- `approve_translation()` - Approve translation entry
- `reject_translation()` - Reject translation entry
- `get_translation_status()` - Get translation approval status
- `add_translation_comment()` - Add comment to translation
- `get_translation_comments()` - Get translation comments
- `vote_translation()` - Vote on translation
- `save_translation_history()` - Save translation history entry
- `get_translation_history()` - Get translation history for entry
- `cleanup_old_approval_logs()` - Clean up old approval logs
- `update_all_log_usernames()` - Update usernames in logs
- `get_recent_translation_activity()` - Get recent translation activity
- `get_translation_stats()` - Get translation statistics
- `get_entries_by_status()` - Get entries by approval status
- `get_unapproved_entries_with_comments()` - Get unapproved entries with comments

**GitHub Sync:**
- `sync_push()` - Manually push local translation data to GitHub.
- `sync_pull()` - Manually pull and merge remote translation data.
- `sync_config_files()` - Manually push shared configuration files.
- `startup_sync()` - Pull data at startup and stream progress to the UI via `updateStartupSyncStatus`.
- `get_sync_status()` - Return sync configuration and status to the frontend.

The exposed routes delegate to `GitHubSync` methods in `src/github_sync.py`. The module methods accept the translation manager and optional progress callback; those are not arguments passed by the frontend.

**Search:**
- `perform_search()` - Database search

**Translation Memory (TM):**
- `tm_test_data_structure()` - Test TM data structure
- `tm_test_migration()` - Test TM migration
- `tm_test_fuzzy_matching()` - Test TM fuzzy matching
- `tm_test_match_performance()` - Test TM match performance
- `tm_test_ui_integration()` - Test TM UI integration
- `tm_find_matches()` - Find TM matches
- `tm_track_usage()` - Track TM entry usage
- `tm_pretranslate_batch()` - Pretranslate batch using TM
- `pretranslate_batch()` - Pretranslate batch with TM
- `tm_test_pretranslate_batch()` - Test TM pretranslate batch
- `tm_get_available_languages()` - Get available TM languages
- `tm_find_cross_language_matches()` - Find cross-language TM matches
- `tm_share_translation()` - Share translation across languages
- `tm_test_cross_language()` - Test cross-language TM
- `tm_get_statistics()` - Get TM statistics
- `tm_get_all_entries()` - Get all TM entries
- `tm_export_tm()` - Export TM to file
- `tm_import_tm()` - Import TM from file
- `tm_test_management()` - Test TM management

**Feature Flags:**
- `get_feature_status()` - Get feature flag status

**Testing:**
- `run_tests()` - Run test suite

**Shutdown:**
- `shutdown_app()` - Shutdown application

### 2. Configuration Management (`src/config_manager.py`)

**Responsibilities:**
- Load/save configuration from JSON files
- Manage language-specific configuration directories (config/<lang>/)
- Manage API keys (separate file for security, global)
- Manage user memory/preferences (per-language)
- Manage API response cache (per-language)
- Seed default archetypes from lore_data

**Configuration Files (Per-Language in config/<lang>/):**
- `formatter_config.json` - Main configuration - partial sync (tag_map, triggers, presets, wall_presets, speaker_archetypes, speaker_notes, tag_display, entry_type_rules)
- `user_settings.json` - User preferences (sync settings, paths, theme, etc.)
- `memory.json` - Learned fixes (source text → wrapped text mappings, archetype assignments)
- `translation_memory.json` - Translation memory entries (synced to GitHub)
- `archetypes.json` - Character archetypes (synced to GitHub)
- `dd1_vocab.json` - DD1 vocabulary (synced to GitHub)
- `other_vocab.json` - Non-DD1 vocabulary (synced to GitHub)
- `anach_definitions.json` - Anachronism definitions (synced to GitHub)
- `archaic_examples.json` - Archaic word examples (synced to GitHub)
- `prefetch_cache.json` - Prefetch manager cache (per-language, not synced)
- `cache.json` - API response cache (per-language, not synced)
- `review_queues_cache.json` - Review queues (per-language, not synced)
- `review_items_cache.json` - Manual translation queue (per-language, not synced)

**Global Files:**
- `keys.json` - API keys (DeepL, OpenRouter) - stored in root directory

**Key Methods:**
```python
switch_language(new_language)  # Switch to different language config
load_all()                    # Load all configuration files
save_config()                 # Save main configuration
load_memory()                 # Load user memory
save_memory()                 # Save user memory
get_key(service)              # Retrieve API key
set_key(service, key)         # Set API key
load_cache()                  # Load API cache
save_cache()                  # Save API cache
load_archetypes()             # Load archetypes from file
save_archetypes()             # Save archetypes to file
load_vocab(file)             # Load vocabulary file
save_vocab(file, data)        # Save vocabulary file
```

### 3. GitHub Sync (`src/github_sync.py`)

**Responsibilities:**
- Synchronize per-language data with GitHub repository
- Push/pull translation data (status, logs, comments) per entry file
- Push/pull language-level files (archetypes, vocab, anach definitions, archaic examples, translation memory)
- Queue pushes after local updates and support periodic background pulls when Auto-Sync is enabled

**Synced Files (Per-Language):**
- `glossary.csv` - Reference/glossary data (per-language; 6-col CSV, meaning `|`-delimited)
- `formatter_config.json` - Main configuration (non-split keys only: triggers, styles, wall_preset, sync_language, pretranslate_settings, config_dir, deepl_target_lang, archetypes, entry_type_rules, replace_rules, ai_prompt, ai_button_prompts, substitution_rules)
- `tag_map.json` - Tag mappings (1,485 entries)
- `presets.json` - Character, first-line, and wall-of-text presets
- `speaker_data.json` - Speaker archetypes and notes
- `tag_display.json` - Tag display settings (1,402 entries)
- `preview_font.json` - Font preview settings
- `anach_definitions.json` - Anachronism definitions
- `archaic_examples.json` - Archaic word examples
- `translation_memory.json` - Translation memory entries (compressed for transfer)
- Entry data: status, logs, comments per source file

**NOT Synced (Local Only):**
- `memory.json` - User's learned fixes
- `user_settings.json` - User preferences (sync settings, paths, theme)
- `prefetch_cache.json` - Performance cache
- `cache.json` - API response cache
- `review_queues_cache.json` - Review queues (per-language)
- `review_items_cache.json` - Manual translation queue (per-language)
- `keys.json` - API keys (global, in the project root)

**Key `GitHubSync` Methods (`src/github_sync.py`):**
```python
sync_push(translation_manager, progress_callback=None)  # Push local data to GitHub
sync_pull(translation_manager, progress_callback=None, on_glossary_changed=None)  # Pull remote data and report progress
is_configured()                  # True when both repository URL and token are set
request_push(urgent=False)       # Queue a delayed push after a local change
start_auto_sync(translation_manager)  # Start periodic pull/push checks
```

**Sync behavior:**
- Configured data is scoped to the active language.
- Local saves queue a push after 30 minutes; comments and glossary edits queue an urgent push after 1 minute. Pending data is also flushed on shutdown.
- The Auto-Sync setting enables periodic background checks, including pulls at 30-minute intervals. The frontend performs one startup pull whenever sync is configured, whether or not Auto-Sync is enabled.
- Entry status and logs are stored per source file. Logs are deduplicated by ID and timestamp when synchronizing.
- Split configuration files are synchronized independently. Unchanged files are skipped using persisted content-hash and remote-SHA caches.

**Entry IDs:**
- Translation records use IDs generated from normalized source text in `translation_manager.generate_entry_id()`.
- Translation Memory has its own entry model; do not assume its IDs use the same scheme.

**Sync Structure on GitHub:**
```
<repo>/
└── <language>/
    ├── formatter_config.json  # Non-split config keys only
    ├── tag_map.json          # Tag mappings
    ├── presets.json          # Character presets
    ├── speaker_data.json     # Speaker archetypes & notes
    ├── tag_display.json      # Tag display settings
    ├── preview_font.json     # Font preview settings
    ├── anach_definitions.json # Anachronism definitions
    ├── archaic_examples.json  # Archaic word examples
    ├── translation_memory.json # Translation memory (compressed)
    └── <sanitized_filename>/  # Per source file
        ├── status.json        # Remote entry status data
        └── logs.json          # Remote translation logs
```

Locally, status and log records are stored in `config/<lang>/translation_data/<source-file>/` as MessagePack (`.mp`) when available, with JSON fallback. GitHub sync uses JSON files for those records.

**Sync Timing:**
- Push (upload): Every 30 minutes (`PUSH_INTERVAL_DEFAULT = 1800s`)
- Pull (download): Every 30 minutes (`PULL_INTERVAL = 1800s`)
- Urgent push (after comments and glossary edits): 1 minute (`PUSH_INTERVAL_COMMENT = 60s`)

**Data Usage Optimization:**
- **Push-side change detection (persisted cache):** Before uploading, each file's content hash is compared against `config/<lang>/.sync_push_cache.json` (a persisted map of `file_path -> sha256`). If unchanged, the upload is skipped entirely with zero network calls. The cache survives app restarts, so a second push of identical data is near-instant.
- **Pull-side change detection (persisted cache + conditional requests):** Each config file's remote SHA is compared against `config/<lang>/.sync_pull_cache.json`. Unchanged files are detected via a GitHub `If-None-Match` conditional request, which returns HTTP 304 with **no body** — so unchanged files cost only a tiny metadata round-trip, never a full content download. Entry-dir pulls use the same persisted SHA cache.
- **Lazy SHA fetching:** The remote SHA needed for an update is fetched only when a file is actually about to be uploaded (not eagerly for every file), so an unchanged push makes no `GET` calls at all.
- **Deterministic TM compression:** `translation_memory.json` is gzipped with `mtime=0` so the compressed bytes are stable between runs, letting the content hash match and the file be skipped when nothing changed.
- **SHA-based change detection** - only downloads files with changed hashes
- **Per-file granularity** - unchanged source files are completely skipped
- **Entry-level timestamp comparison** - only updates newer entries
- **Log deduplication** by ID+timestamp
- **Translation memory compressed** with gzip (~4x reduction, `mtime=0` for stable hashes)
- **Large files fetched** via direct `download_url` (binary, not base64)
- **Dirty file tracking** - only pushes modified files
- **Startup sync window:** On launch, the frontend checks `get_sync_status()` and calls `startup_sync()` only when both the repository and token are configured. Progress is sent to the startup modal through `updateStartupSyncStatus`; unconfigured clients do not show the sync modal.
- **Glossary cache reload after pull (conditional):** A GitHub pull can update `glossary.csv` without going through `save_reference_entry`. To prevent the References panel from showing stale cached data (e.g. a multi-option meaning rendered as a single entry), `sync_pull()` tracks whether a LoreEngine-dependent file (`glossary.csv` / `archetypes.json`) **actually changed** this pull and only then invokes the glossary reload hook (`_reload_glossary_caches()`). Unchanged pulls — or pulls that only touched entry data / translation memory — do **not** trigger the reload, so the prefetch cache is preserved instead of being wiped and forcing every entry to recompute. The hook is registered once via `GitHubSync.set_glossary_reload_hook()` and fires for manual pulls, the startup fetch, and the background auto-sync loop alike.

**Sync Caches (Per-Language, Persisted):**
- `config/<lang>/.sync_push_cache.json` - maps pushed file paths to content hashes (survives restarts)
- `config/<lang>/.sync_pull_cache.json` - maps pulled file paths (config + entry status) to remote SHAs (survives restarts)

### 4. API Handler (`src/api_handler.py`)

**Responsibilities:**
- Abstract external API calls
- Handle authentication
- Error handling and rate limiting
- API key sanitization

**Classes:**
- `DeepLClient` - DeepL translation API wrapper
- `OpenRouterClient` - OpenRouter AI chat API wrapper

**Features:**
- Automatic API endpoint selection based on key type (free vs pro)
- Rate limit detection
- Timeout handling
- Error message sanitization

### 5. Translation Engine (`src/translator_engine.py`)

**Responsibilities:**
- Text wrapping with tag awareness
- Simulated length calculation (tags count as configured lengths)
- Erroneous line break detection and removal
- Stub line balancing
- In-universe vocabulary replacement

**Key Methods:**
```python
get_simulated_len(text)           # Calculate length with tag simulation
strip_erroneous_breaks(text)      # Remove non-intentional line breaks
master_tag_wrap(text, limit)      # Main wrapping algorithm
apply_in_universe(text, replacements) # Apply archaic replacements
clean_and_wrap(text, limit)       # Clean and wrap text
```

**Algorithm:**
1. Strip erroneous line breaks (preserving intentional breaks after sentence-ending punctuation)
2. Wrap each intentional segment independently
3. Balance stub lines by pulling words from preceding lines (never across segment boundaries)

### 5b. Pretranslate Batch (`main.py`)

**Entry points:**
- `pretranslate_by_keys(tm_threshold, tm_min_quality, skip_pretranslated)` — scans watched
  folders for entries matching the configured ENTRY_KEYS triggers, queues them, and starts
  the batch.
- `pretranslate_batch(items, ...)` — thread-spawning wrapper.
- `_pretranslate_batch_run(items, ...)` — the worker (runs in a background daemon thread so
  progress streams to the frontend while slow API calls execute).

**Per-item order of operations:**
1. Translation Memory (high-confidence matches, threshold/quality from `pretranslate_settings`).
2. OpenRouter AI (if key configured and enabled).
3. DeepL (fallback if no OpenRouter key or disabled).

All pre-translated entries are marked `pre-translated` (never `approved`).

**Timeout & retry (added 2026-07-18):**
- Each blocking API call runs via `_cancelable_api_call(fn, timeout=120)`, which polls
  `_pretranslate_cancel` in a daemon thread. A timeout returns `Cancelled (timeout)`; a real
  user cancel returns `Cancelled`.
- On a **timeout**, the SAME item is retried up to `PRETRANSLATE_MAX_RETRIES = 3` times
  (free-tier models are slow and routinely exceed 15s). After exhausting retries the item is
  skipped. A **real user cancel** (`cancel_pretranslate`) stops the whole batch immediately.
- Rate limits between calls: `OPENROUTER_RATE_LIMIT = 5.0s`, `DEEPL_RATE_LIMIT = 2.0s`.
- Frontend (`web/app.js`) uses a no-progress watchdog (`waitForPretranslateDone`, 10-minute
  silence cap) instead of a flat timeout, so batches of any size complete without being cut
  off early.

### 6. Lore Engine (`src/lore_engine.py`)

**Responsibilities:**
- Load and manage lore/glossary data from CSV files
- Scan text for lore terms
- Manage archetypes (character personality types)
- Provide in-universe vocabulary replacements
- Detect anachronisms (modern words that shouldn't exist in fantasy setting)
- Reference editing (add/edit glossary terms from the UI)

**Data Sources:**
- Glossary CSV - Per-language reference data at `config/<lang>/glossary.csv` (synced to GitHub). The legacy `bible.csv` / `DDON_BIBLE_V2.txt` is no longer used.

**Glossary CSV Format:**
- 6 columns: `[term, meaning, '', '', '', description]`
- `meaning` uses `|` to delimit multiple translations/meanings (e.g. `enhance|Enhance (the crafting option)|reinforce|strengthen`). Commas and semicolons are preserved inside a meaning.
- `description` is free-text notes for the term.

**Reference Editing (UI):**
- The right sidebar shows glossary suggestions. Each Japanese term is rendered as a clickable `.lore-term-link` that opens the reference editor modal (`editReferenceFromPanel(term)` → `eel.get_reference_entry(term)` → `openReferenceModal`).
- Each English meaning is a clickable `.lore-en` span that inserts the suggestion into the editor.
- `eel.save_reference_entry(term, meaning, description, existing_term)` writes to `config/<lang>/glossary.csv` via `save_reference_entry_to_csv()`, matching by `existing_term` or `term` and updating in place or appending. On save, the lore engine reloads the glossary and the per-line lore context cache is cleared. The prefetch cache is **targeted**: only the cached entries whose source text contains the changed term are invalidated (`PrefetchManager.invalidate_by_term(term)`), so the rest of the cache stays warm instead of re-running every entry.

**Key Methods:**
```python
load_data(bible_path, glossary_path) # Load lore data from CSV (bible_path now passed as "")
scan_text(jp_text)                  # Scan for lore terms -> list of (jp_term, en_term)
save_reference_entry_to_csv(path, term, meaning, description, existing_term)  # Write 6-col rows
get_archetype_options()             # Get available archetypes
get_in_universe_replacements()      # Get modern→archaic word map
```

**Archetypes:**
Character personality types that influence translation style (e.g., "Noble", "Peasant", "Scholar"). Each archetype has:
- Name
- Notes (translation guidelines)
- Associated vocabulary patterns

### 7. Gloss Engine (`src/gloss_engine.py`)

**Responsibilities:**
- Japanese morpheme tokenization using optional Janome
- Dictionary lookup using optional Jamdict and its local database
- Integration with lore map for project-specific terms
- Async tokenization with callback support

**Dependencies:**
- Janome and Jamdict are not required application dependencies.
- Users can install the packages and download the dictionary database from Settings → Optional Features.
- Missing packages or database disable gloss lookup without blocking the rest of the application.

**Key Features:**
- Lazy loading (soft-fail if dependencies missing)
- Thread-safe for reads
- Lore map integration (project terms override dictionary)
- POS filtering (particles, aux verbs get empty candidates)

**Output:**
```python
GlossToken(
    surface,    # Exact text as it appears
    base,       # Dictionary/base form
    pos,        # Part of speech (noun/verb/adj/etc)
    candidates, # Translation glosses (up to MAX_CANDS)
    is_lore     # True if from project lore map
)
```

### 8. Translation Memory (`src/translation_memory.py`)

**Responsibilities:**
- Manage translation memory entries (source → translation mappings)
- Fuzzy matching for finding similar translations
- Cross-language TM sharing
- Auto-substitution based on TM matches
- TM management (export, import, statistics)

**Data Structure:**
```python
TM Entry:
{
    "id": str,                    # UUID
    "source": str,                # Source text (Japanese)
    "translation": str,           # Translation (English)
    "context": dict,              # Context metadata
    "quality": str,               # "approved" | "draft"
    "timestamp": str,            # ISO format timestamp
    "match_count": int,          # Usage statistics
    "last_used": str | None      # Last used timestamp
}
```

**Storage:**
- Per-language JSON file: `config/<lang>/translation_memory.json`
- Structure: `{"version": 2, "entries": [...], "stats": {...}}`
- Large files (>1000 entries) saved without indentation to prevent corruption

**Fuzzy Matching Algorithm:**
The `FuzzyMatcher` class uses multiple similarity metrics:
- **N-gram similarity** (Jaccard index on 3-grams) - character-level overlap
- **Word order similarity** (difflib.SequenceMatcher) - sequence matching
- **Levenshtein distance** - edit distance with lenient scoring
- **Punctuation similarity** - ignores punctuation and Japanese particles
- **Length similarity** - penalizes significant length differences
- **Tag similarity** - tag-aware matching for HTML/XML and placeholder tags

**Japanese Particle Handling:**
Common particles (の, を, に, が, へ, と, で) are removed during normalization for more lenient matching.

**Weights:**
- Levenshtein: 25%
- Word order: 30%
- Punctuation: 20%
- Length: 10%
- N-gram: 10%
- Tag: 5%

**Match Sorting:**
When multiple entries have the same similarity score, they are sorted by timestamp (newest first) to prioritize recent translations.

**Key Methods:**
```python
add_entry(entry)              # Add new TM entry
get_entry(entry_id)           # Retrieve entry by ID
delete_entry(entry_id)        # Delete entry
find_matches(query, entries, threshold)  # Find fuzzy matches
calculate_similarity(s1, s2)  # Calculate overall similarity score
export_tm(language)           # Export TM for specific language
import_tm(data, language)     # Import TM for specific language
get_statistics()              # Get TM statistics
```

**Cross-Language TM:**
The `CrossLanguageTM` class enables sharing translation memories between languages:
- Load TM from any language directory
- Merge entries from multiple languages
- Export merged TM to target language

### 9. Batch Runner (`src/batch_runner.py`)

**Responsibilities:**
- Background batch scanning of CSV files
- Multi-threaded execution
- Progress reporting via callbacks
- Queue population (tag, wall, dash, anach)

**Settings:**
```python
@dataclass
class BatchSettings:
    limit: int              # Character limit
    wall_limit: int         # Wall text limit
    triggers: List[str]     # Entry triggers
    do_in_universe: bool    # Apply in-universe replacements
    folders: List[str]      # Watched folders
    tag_map: Dict           # Tag → simulated length
    entry_type_rules: Dict  # Entry type → tag rules
    replace_rules: List     # Find/replace rules
    preview_mode: bool      # Preview mode flag
```

**Scan Process:**
1. Collect all CSV files from watched folders
2. For each file, read and process rows
3. Check entry triggers
4. Apply find/replace rules
5. Apply in-universe replacements (if enabled)
6. Check character limits (tag, wall, dash)
7. Scan for anachronisms
8. Populate queues with issues found
9. Report progress via callbacks

### 10. File Utilities (`src/file_utils.py`)

**Responsibilities:**
- CSV file discovery in directories
- CSV reading with delimiter sniffing
- Encoding handling (UTF-8-BOM)

**Key Functions:**
```python
_get_csv_files(folders)  # Recursively find all CSV files
_read_csv(path)         # Read CSV with delimiter detection
```

### 9. Web Frontend (`web/`)

#### HTML Structure (`index.html`)
- Single-page application with tab-based navigation
- Three main tabs: Dashboard, Review/Editor, Database Search
- Modal dialogs for settings and editing
- Inline tooltip for keyboard shortcuts

#### JavaScript Controller (`app.js`)
- State management (localStorage persistence)
- Tab switching logic
- Dashboard data loading
- Review/Editor queue management
- Search functionality
- Settings management
- AI chat integration
- Keyboard shortcuts
- Eel RPC calls to Python backend

**State Structure:**
```javascript
state = {
    currentTab: 'dashboard',
    reviewer: {
        currentIdx: 0,
        mode: 'review',  // 'review' | 'translate'
        fullQueue: null,
        showTranslated: false,
        anachRanges: [],
    },
    search: {
        results: [],
        sentToEditor: [],
    },
    standardLimit: 50,
    maxLines: 5,
}
```

#### Stylesheets (`style.css`)
- CSS custom properties for theming (dark/light mode)
- Flexbox-based layouts
- Responsive design
- Modal styling
- Panel toggle animations

### Search and Editor UI (`web/`)

Search, review, and translation editing are parts of the Eel-hosted single-page web interface, not separate Tkinter windows. `perform_search()` handles database search, while the frontend calls `load_csv_for_translation()` to load translation rows and `apply_fix()` to save an edit.

## Data Flow

### Batch Scan Flow

```
User clicks "Start Scan"
    ↓
Frontend calls eel.start_batch_scan()
    ↓
Python main.py spawns background thread
    ↓
batch_runner.run_batch() executes
    ↓
For each CSV file:
    - Read file (with caching)
    - For each row:
        - Check entry triggers
        - Apply find/replace rules
        - Apply in-universe replacements (if enabled)
        - Check character limits (tag, wall, dash)
        - Scan for anachronisms
        - Add to appropriate queue
    ↓
Progress callbacks update UI
    ↓
Done callback fires Review Editor
```

### Review/Editor Flow

```
User navigates to Review/Editor tab
    ↓
Frontend loads translation rows with eel.load_csv_for_translation()
    ↓
Python returns rows and associated review/context data
    ↓
User edits translation
    ↓
Frontend calls eel.apply_fix()
    ↓
Python updates the source CSV and translation records
    ↓
User can request AI assistance
    ↓
Frontend calls eel.send_ai_chat()
    ↓
Python calls OpenRouter API
    ↓
Response displayed in AI panel
```

### Translation Flow

```
User selects text and clicks "Translate"
    ↓
Frontend requests a suggestion through the DeepL action
    ↓
Python main.py calls DeepLClient.translate() through get_deepl_suggestion()
    ↓
DeepLClient makes HTTP request to DeepL API
    ↓
Response cached in cache.json
    ↓
Result returned to frontend
    ↓
Frontend updates translation field
```

### DeepL Batch Fetching Flow

```
Frontend loads entry and checks prefetch cache
    ↓
If cache missing deepl_suggestion or gloss_result:
    ↓
Frontend calls eel.fetch_deepl_batch(category, items, start_idx, count)
    ↓
Python main.py fetches DeepL translations for batch (current + next N entries)
    ↓
For each entry in batch:
    - Check cache.json for existing translation
    - If not cached, call DeepLClient.translate()
    - Store result in cache.json
    - Update prefetch_cache.json with deepl_suggestion
    ↓
Frontend polls prefetch cache for updated data
    ↓
When deepl_suggestion appears in cache, frontend populates UI
```

## Communication Patterns

### Python to JavaScript (Eel)

**Python side:**
```python
@eel.expose
def some_function(param):
    result = do_work(param)
    return result
```

**JavaScript side:**
```javascript
const result = await eel.some_function(param)();
```

### JavaScript to Python (Eel)

**JavaScript side:**
```javascript
eel.some_python_function(param)(result => {
    console.log(result);
});
```

**Python side:**
```python
@eel.expose
def some_python_function(param):
    return result
```

### Callback Pattern (Async Operations)

For long-running operations (batch scan, AI chat), Python uses callbacks:

```python
def run_batch(settings, ..., log_fn, progress_fn, done_fn):
    # Do work
    log_fn("Processing file...")
    progress_fn(50)
    # More work
    done_fn(limit, wall_limit)
```

JavaScript registers these callbacks:
```python
eel.run_batch(settings)(
    log => appendLog(log),
    pct => updateProgress(pct),
    (limit, wall_limit) => onDone(limit, wall_limit)
)
```

## Configuration Management

### Configuration Hierarchy

**Per-Language Configuration (config/<lang>/):**
```json
formatter_config.json (Main Config)
├── folders: []              # Watched directories
├── triggers: []             # Entry trigger strings
├── tag_map: {}              # Tag → simulated length
├── presets: {}              # Character limit presets
├── first_line_presets: {}   # Optional first-line limits; Chatbox (NPC) reserves speaker + ": " + up to 9 timestamp chars
├── wall_presets: {}         # Wall limit presets
├── archetypes: {}           # Character archetypes (now separate file)
├── entry_type_rules: {}     # Entry type → tag rules
├── replace_rules: []        # Find/replace rules
├── ai_prompt: ""     # AI system prompt (used for both chat and batch pre-translation)
├── ai_button_prompts: {}    # AI button prompts
└── ...

user_settings.json (User Preferences)
├── github_repo: ""          # GitHub repository URL for sync
├── github_token: ""         # GitHub personal access token
├── sync_nickname: ""       # GitHub commit nickname
├── sync_auto: false         # Auto-sync enabled
├── assets_path: ""         # Assets directory path
├── theme_mode: "dark"      # Theme preference
├── dark_mode: true          # Dark mode enabled
├── in_universe: true        # In-universe language enabled
├── openrouter_models: []   # Available AI models
├── selected_openrouter_model: "" # Selected AI model
├── preview_mode: true       # Preview mode enabled
├── show_paid_models: false # Show paid AI models
├── selected_preset: ""     # Selected limit preset
├── custom_dark_theme: {}   # Custom dark theme colors
├── custom_light_theme: {}  # Custom light theme colors
└── last_stats: {}          # Last calculated statistics

memory.json (User Memory)
├── [source text]: [wrapped text]  # Learned fixes from manual edits
├── [speaker]: [archetype]         # Archetype assignments
└── ...

archetypes.json (Character Archetypes - Synced to GitHub)
├── [key]: {
│   ├── name: ""              # Display name
│   ├── professions: []       # Associated professions
│   └── notes: ""             # Translation guidelines
│   }
└── ...

dd1_vocab.json (DD1 Vocabulary - Synced to GitHub)
├── [modern_word]: [archaic_word]  # Modern → archaic word mappings
└── ...

other_vocab.json (Non-DD1 Vocabulary - Synced to GitHub)
├── [modern_word]: [archaic_word]  # Modern → archaic word mappings
└── ...

anach_definitions.json (Anachronism Definitions - Synced to GitHub)
├── dd1_definitions: {}      # DD1-sourced definitions
└── other_definitions: {}    # Other-sourced definitions

archaic_examples.json (Archaic Word Examples - Synced to GitHub)
├── dd1_examples: {}         # DD1-sourced examples
└── other_examples: {}       # Other-sourced examples

### AI System Prompt & House Style

The AI system prompt (`DEFAULT_AI_PROMPT` in `main.py`) is used for **both** the chat
assistant and batch pre-translation. It can be overridden per-language via the `ai_prompt`
key in `formatter_config.json` (edited through Settings → AI Prompts). If `ai_prompt` is
empty/unset, the constant is used. The prompt is assembled at runtime by appending:

1. A `{character_voice_note}` placeholder (filled from the speaker's archetype notes).
2. `CHARACTER ARCHETYPE FOR <speaker>` notes (if a speaker archetype is assigned).
3. `GLOSSARY` terms (DD1 vocab → other vocab → lore terms) scanned from the source text.
4. `_target_language_instruction()` — ties output to the active settings language.

**Target language classification (`_target_language_instruction` + `_LANGUAGE_NAMES`):**
The prompt names the target language (e.g. "English") from a language-code → name map.
There is **no separate register/tone field** — register is defined entirely by the house
style below, which is the same for every target language.

**House style — "archaized modern English":**
The default register is **archaized modern English** (lightly archaized contemporary
English): modern grammar and syntax with archaic *vocabulary* woven in. The archaic feel
must come ONLY from word choice (`'tis`, `naught`, `ere`, `mayhap`, `afore`, `nigh`,
`hither`, `yon`, `whence`, `albeit`), never from the second-person pronoun system or verb
endings. Standard contractions (`don't`, `it's`, `we're`) are correct and used freely.

**Absolute bans (REGISTER GUARDRAILS) — no exceptions unless the character-voice note
explicitly demands them:**
- Never use `thou` / `thee` / `thy` / `thine` — always `you` / `your`.
- Never use Early Modern / Shakespearean verb forms: `-est` / `-eth` endings
  (`thinkest`, `dost`, `hath`, `maketh`) or `thou art/dost/hast`. Use `you are/do/have`.
- Never use `ye` as a pronoun for "you" (`what think ye` → `what think you`).

If a line starts forming with thou/thee/-est/-eth, the model is instructed to stop and
rewrite it in archaized modern English. This was tightened on 2026-07-18 after the model
kept drifting into Shakespearean/Early Modern English.

prefetch_cache.json (Prefetch Cache - Local Only)
├── [category::idx]: {
│   ├── timestamp: 0          # Cache timestamp
│   ├── lore_context: {}     # Lore context results
│   ├── anachronisms: []     # Anachronism scan results
│   ├── adjacent_context: {} # Adjacent context results
│   ├── gloss_result: []     # Glossary lookup results
│   ├── tm_matches: []       # Translation memory matches
│   └── deepl_suggestion: str # DeepL translation (populated by fetch_deepl_batch)
│   }
└── ...

cache.json (API Cache - Local Only)
├── translation_cache: {}     # DeepL translation cache
└── ai_chat_cache: {}        # OpenRouter AI chat cache

review_queues_cache.json (Review Queues - Local Only, Per-Language)
├── tag: []                  # Tag-related issues queue
├── wall: []                 # Wall limit violations queue
├── dash: []                 # Dash issues queue
└── anach: []                # Anachronisms queue

review_items_cache.json (Manual Translation Queue - Local Only, Per-Language)
└── []                       # Manual translation items

**Global Configuration (root directory):**
```json
keys.json (API Keys)
├── deepl_api_key: ""
└── openrouter_api_key: ""
```

### Configuration Loading Order

1. `keys.json` loaded on startup (global)
2. `config/<language>/formatter_config.json` loaded on startup
3. Default archetypes seeded from `lore_data.py` if missing
4. `config/<language>/memory.json` loaded for user preferences
5. `config/<language>/user_settings.json` loaded for user settings
6. `config/<language>/translation_memory.json` loaded for translation memory
7. `config/<language>/cache.json` loaded for API responses
8. Language-specific vocab files loaded (dd1_vocab.json, other_vocab.json)
9. Language-specific lore files loaded (archetypes.json, anach_definitions.json, archaic_examples.json)

### Language Switching

When switching languages (e.g., from English to Arabic):
1. `config_manager.switch_language(new_language)` is called
2. Configuration directory changes to `config/<new_language>/`
3. All language-specific files are reloaded:
   - formatter_config.json
   - memory.json
   - user_settings.json
   - translation_memory.json
   - archetypes.json
   - dd1_vocab.json
   - other_vocab.json
   - anach_definitions.json
   - archaic_examples.json
   - prefetch_cache.json
   - cache.json
   - review_queues_cache.json
   - review_items_cache.json
4. Lore engine is invalidated (vocabulary changed)
5. Translation memory is reloaded for the new language
6. Frontend is notified to reload settings and refresh UI
7. GitHub sync operations automatically use the new language folder

## External Dependencies

### Required Runtime Packages

```
eel>=0.16.0       # Python-JavaScript IPC
requests>=2.31.0  # HTTP client for API calls
msgpack>=1.0.0    # Local translation-data serialization
Pillow>=10.0.0    # Preview-image generation
```

`main.py` checks for the required runtime packages at startup and offers to install any that are missing.

### Optional Python Packages

```
rapidfuzz>=3.0.0  # Accelerates fuzzy matching; translation_memory.py has a fallback
janome             # Japanese tokenizer used by optional gloss lookup
jamdict>=1.0.0     # Dictionary package used by optional gloss lookup
```

The Jamdict database is a separate, large download initiated explicitly from Settings → Optional Features. It is not downloaded during startup or required for other application features.

### External APIs

**DeepL API**
- Purpose: Machine translation (Japanese to English)
- Endpoints:
  - Free: `https://api-free.deepl.com/v2/translate`
  - Pro: `https://api.deepl.com/v2/translate`
- Authentication: API key in header

**OpenRouter API**
- Purpose: AI chat assistance
- Endpoint: `https://openrouter.ai/api/v1/chat/completions`
- Authentication: Bearer token in header
- Models: Configurable (default: `openrouter/auto`)

### Frontend Dependencies

**Google Fonts**
- Inter (UI font)
- Material Symbols Outlined (icons)

**Eel Bridge**
- Python-JavaScript IPC handled by Eel framework
- No separate eel.js file in web directory

## Threading Model

### Main Thread
- Eel event loop
- UI rendering (web frontend)
- Eel route execution

### Background Threads
- Batch scanning (batch_runner.py)
- AI chat requests (api_handler.py)
- Glossary lookup (gloss_engine.py - async mode)

### Thread Safety
- CSV cache protected by `_csv_cache_lock`
- Lore engine protected by `_lore_engine_lock`
- Gloss engine protected by `_gloss_engine_lock`
- Gloss cache protected by `_gloss_cache_lock`
- Lore context cache protected by `_lore_context_cache_lock`
- Prefetch manager protected by `_lock`
- Gloss engine internal state protected by `_lock`
- Config manager not thread-safe (assumed single-threaded access)

## Caching Strategy

### CSV Read Cache
- Key: File path
- Value: (raw_text, dialect, rows) with timestamp
- Lifetime: Until manual clear or application restart
- Invalidation: Automatic based on file modification time (skips files written by app)

### API Response Cache
- Key: Request signature (text, target_lang, source_lang for DeepL; messages, model for OpenRouter)
- Value: API response with timestamp
- Lifetime: 7 days (604800 seconds)
- Invalidation: Automatic TTL-based expiration on access

### Gloss Cache (In-Memory)
- Key: Japanese text
- Value: Glossary lookup results
- Lifetime: Until manual clear or application restart
- Invalidation: Refreshed when glossary-derived data changes; manual via `clear_gloss_cache()`
- Note: Cleared when lore_map updates to ensure gloss window shows current lore context

### Lore Context Cache (In-Memory)
- Key: Japanese text
- Value: Lore context lookup results
- Lifetime: Until application restart
- Invalidation: Cleared on glossary save (`save_reference_entry`) and on post-pull glossary reload (`_reload_glossary_caches`); automatic based on file modification time (glossary.csv)
- Note: Lore data is static; only changes when adding/modifying lore entries

### Prefetch Cache
- Key: Category + index (`{category}::{idx}`)
- Value: Cached results with timestamp
- Lifetime: 7 days (604800 seconds)
- Purpose: Pre-load commonly accessed items (local-only operations)
- Invalidation: Automatic TTL-based expiration on load; **targeted** invalidation by term
- **Cached Data:**
  - `jp`: Source Japanese text (stored so entries can be target-invalidated by term)
  - `lore_context`: Lore context scan results
  - `anachronisms`: Anachronism detection results
  - `adjacent_context`: Adjacent lines from source file
  - `gloss_result`: Glossary lookup results
  - `tm_matches`: Translation memory fuzzy matches
  - `deepl_suggestion`: DeepL translation (populated by `fetch_deepl_batch`)
- **Targeted invalidation:** `PrefetchManager.invalidate_by_term(term)` removes only the cached entries whose `jp` text contains `term`. Used when a glossary term is added/updated so only the affected lines recompute — the rest of the (potentially large) cache is preserved. A full `clear_cache()` is reserved for post-pull glossary reloads (where any term may have changed).
- **Note:** DeepL suggestions are populated by the separate `fetch_deepl_batch()` function, not by PrefetchManager

### Review Queue
- Lifetime: Until manual clear or application restart
- Invalidation: Manual via `clear_queue()`

### Log
- Lifetime: Until manual clear or application restart
- Invalidation: Manual via `clear_log()`

## Error Handling

### API Errors
- DeepL: Rate limiting (429), authentication (403), network errors
- OpenRouter: Authentication (401/403), model not found (404), rate limiting (429)
- Handled via try/except with user-friendly error messages

### File I/O Errors
- Missing files: Graceful skip with warning
- Encoding errors: UTF-8-BOM handling
- CSV parsing errors: Fallback to excel dialect

### Missing Dependencies
- Janome/Jamdict: Soft-fail, gloss engine reports unavailable
- API keys: Validation on use, user prompted to configure

## Security Considerations

### API Keys
- Stored in separate `keys.json` file
- Not committed to version control (in .gitignore)
- Sanitized to remove non-ASCII characters
- Never logged or displayed in full

### File Access
- CSV operations target configured/watched folders and files selected through the UI.
- User-selected paths are used for application data and assets; CSV contents are treated as trusted input, not sandboxed.

### External API Calls
- All API calls go through configured handlers
- No direct user-supplied URLs
- Timeout configured to prevent hanging

## Performance Optimization

### Lazy Initialization
- LoreEngine and GlossEngine initialized on first use
- Optional Jamdict packages and dictionary data are installed/downloaded only after a user requests them in Settings → Optional Features
- CSV files read only when accessed

### Caching
- CSV read cache prevents repeated file I/O
- API response cache prevents redundant API calls
- Prefetch cache pre-loads commonly accessed items

### Batching
- CSV writes batched to reduce file I/O
- Batch scanning processes all files in one pass
- Queue-based processing for review items

### Async Operations
- Batch scanning in background thread
- AI chat requests async
- Glossary lookup async option

## Known Limitations

1. **Concurrent Access**: No support for multiple simultaneous users

## Future Architecture Considerations

1. **Database Backend**: Consider SQLite for better query performance
2. **Plugin System**: Allow custom analyzers and formatters
3. **Real-time Collaboration**: WebSocket support for multi-user editing
4. **Docker Deployment**: Containerize for easier deployment
