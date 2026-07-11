# Tibia Loot Pipeline

A complete pipeline for collecting items and loot data from TibiaWiki, reviewing inconsistencies, applying manual corrections, generating a final Canary-compatible JSON file, and automatically updating monster Lua files.

The program replaces several separate scripts with a single organized workflow:

```text
TibiaWiki
   ↓
Item and ID catalog
   ↓
Raw monster loot
   ↓
Pending issues report
   ↓
Manual corrections
   ↓
Validated final build
   ↓
Application to Lua files
```

---

## Overview

The pipeline performs the following tasks:

- collects item pages from TibiaWiki categories;
- automatically paginates large categories using `cmcontinue`;
- extracts item IDs from wikitext;
- collects monster loot through the MediaWiki API;
- tries both the regular page name and the page name with the `(Creature)` suffix;
- reads the `Loot` section directly from the HTML;
- ignores entries such as `Empty`, `Nothing`, and `None`;
- collects drop chances from the main page;
- uses `Loot Statistics:<monster>` as a fallback for missing chances;
- selects, from multiple historical statistics blocks, the block with the highest kill count for each item;
- supports global item corrections;
- supports monster-specific corrections;
- removes invalid items from the build without blocking the monster;
- automatically removes the `(Creature)` suffix from the final name used by the server;
- generates reports for ignored items, warnings, and errors;
- locates Lua files using the name in `Game.createMonsterType(...)`;
- replaces only the `monster.loot` block;
- creates backups before changing files;
- supports simulation with `--dry-run`;
- supports applying loot to only one monster with `--monster`.

---

## Requirements

- Python 3.10 or newer;
- internet access;
- dependencies:

```bat
python -m pip install requests beautifulsoup4
```

Using a virtual environment is also recommended:

```bat
python -m venv .venv
.venv\Scripts\activate
python -m pip install requests beautifulsoup4
```

---

## Expected structure

```text
project/
├─ tibia_loot_pipeline.py
├─ data/
│  ├─ wiki_items_raw.json
│  ├─ wiki_loots_raw.json
│  ├─ corrections.json
│  └─ loots_final.json
├─ reports/
│  ├─ review_pending.json
│  ├─ apply_dry_run.json
│  └─ apply_result.json
└─ backup_loot/
   └─ YYYY-MM-DD_HH-MM-SS/
```

The folders are created automatically when needed.

---

# Recommended workflow

## 1. Initialize the project

```bat
python tibia_loot_pipeline.py init
```

Creates:

```text
data/corrections.json
```

The file is only created if it does not already exist.

---

## 2. Collect items and IDs

```bat
python tibia_loot_pipeline.py collect-items
```

Output:

```text
data/wiki_items_raw.json
```

The collection process is incremental:

- already processed categories are skipped;
- existing items are reused;
- the process can be interrupted and resumed;
- the file is saved periodically.

### Collect a specific category

```bat
python tibia_loot_pipeline.py collect-items --category Others
```

You can repeat `--category`:

```bat
python tibia_loot_pipeline.py collect-items ^
  --category Others ^
  --category Quest_Items ^
  --category Documents_and_Papers
```

### Accepted category formats

```bat
python tibia_loot_pipeline.py collect-items --category Version_12.20.8834_Implementations
```

```bat
python tibia_loot_pipeline.py collect-items --category "Category:Version_12.20.8834_Implementations"
```

```bat
python tibia_loot_pipeline.py collect-items --category "https://tibia.fandom.com/wiki/Category:Version_12.20.8834_Implementations"
```

Even if the URL contains `?pagefrom=...#mw-pages`, the program removes that part and uses the correct API pagination.

### Force a new collection

```bat
python tibia_loot_pipeline.py collect-items --force
```

### HTTP options

```bat
python tibia_loot_pipeline.py collect-items ^
  --delay 0.20 ^
  --timeout 30 ^
  --retries 3
```

- `--delay`: delay between requests;
- `--timeout`: maximum time per request;
- `--retries`: retry attempts after an error.

---

## 3. Collect monster loot

### From local monster files

```bat
python tibia_loot_pipeline.py collect-loots ^
  --monsters-dir "C:\path\to\data\monster"
```

The script recursively scans `.lua` files and identifies monster names from:

```lua
Game.createMonsterType("Monster Name")
```

Output:

```text
data/wiki_loots_raw.json
```

### Collect a specific monster

```bat
python tibia_loot_pipeline.py collect-loots --monster "Baby Dragon"
```

The option can be repeated:

```bat
python tibia_loot_pipeline.py collect-loots ^
  --monster "Baby Dragon" ^
  --monster "Orc" ^
  --monster "Dragon Lord"
```

### Collect the entire creatures category

```bat
python tibia_loot_pipeline.py collect-loots --all-wiki
```

Default category:

```text
Creatures
```

Custom category:

```bat
python tibia_loot_pipeline.py collect-loots ^
  --all-wiki ^
  --creature-category "Bosses"
```

### Force a new collection

```bat
python tibia_loot_pipeline.py collect-loots ^
  --monsters-dir "C:\path\to\data\monster" ^
  --force
```

---

# How loot collection works

For each monster, the program tries:

```text
Monster Name
```

and then:

```text
Monster Name (Creature)
```

Example:

```text
Baby Dragon
Baby Dragon (Creature)
```

The matched page is saved with `page_title` and `source_url`. The `Loot` section is located in the HTML and the tables are converted to JSON.

---

# Loot Statistics

When an item does not have a chance on the main page, the program tries to query:

```text
Loot Statistics:<Monster Name>
```

If several historical blocks exist, the program selects, for each item, the entry from the block with the highest kill count.

The chance from the main page always has priority. Loot Statistics only fills missing chances.

Alternative values remain stored in the raw JSON for auditing.

---

## 4. Generate the pending issues report

```bat
python tibia_loot_pipeline.py review
```

Output:

```text
reports/review_pending.json
```

The report includes:

- items without IDs;
- items without chances;
- monsters whose collection failed;
- monsters that use each pending item;
- suggested correction structures.

### Review with fuzzy matching

```bat
python tibia_loot_pipeline.py review --fuzzy
```

Custom cutoff:

```bat
python tibia_loot_pipeline.py review ^
  --fuzzy ^
  --fuzzy-cutoff 0.90
```

The lower the value, the higher the risk of an incorrect match.

---

# Manual corrections

File:

```text
data/corrections.json
```

Basic structure:

```json
{
  "version": 1,
  "items": {},
  "monsters": {}
}
```

## Global item correction by ID

```json
{
  "items": {
    "Dead Frog (Item)": {
      "id": 34237,
      "canonical_name": "Dead Frog",
      "ignore": false
    }
  }
}
```

- the key is the name found on the Wiki;
- `id` is the ID used by Canary;
- `canonical_name` is the final display name;
- `ignore` defines whether the item should be ignored.

Resolution uses the original Wiki name. `canonical_name` only changes the final output name.

## Alias

```json
{
  "items": {
    "Rusty Armor": {
      "alias": "Rusted Armor",
      "ignore": false
    }
  }
}
```

## Ignore an item

```json
{
  "items": {
    "Music Sheet": {
      "ignore": true
    }
  }
}
```

## Correct a chance globally

```json
{
  "items": {
    "Item Name": {
      "id": 12345,
      "chance_percent": 2.5,
      "max_count": 1,
      "ignore": false
    }
  }
}
```

You may also provide `chance_canary` directly.

## Correct quantity

```json
{
  "items": {
    "Gold Coin": {
      "min_count": 1,
      "max_count": 100
    }
  }
}
```

## Monster-specific correction

```json
{
  "monsters": {
    "Orc": {
      "ignore": false,
      "replace_all_loot": false,
      "loot": [
        {
          "item": "Gold Coin",
          "id": 3031,
          "chance_percent": 85.0,
          "min_count": 1,
          "max_count": 14,
          "ignore": false
        }
      ]
    }
  }
}
```

With `replace_all_loot: false`, the manual loot is merged with the collected loot.

With `replace_all_loot: true`, the collected loot is discarded and completely replaced.

## Remove an item from a monster

```json
{
  "monsters": {
    "Monster Name": {
      "replace_all_loot": false,
      "loot": [
        {
          "item": "Item Name",
          "ignore": true
        }
      ]
    }
  }
}
```

## Generic item with multiple variants

For generic names such as `Secret Instruction`, ignore the generic entry and add the variants per monster:

```json
{
  "items": {
    "Secret Instruction": {
      "ignore": true
    },
    "Secret Instruction (Silver)": {
      "id": 31435,
      "canonical_name": "Secret Instruction (Silver)",
      "ignore": false
    },
    "Secret Instruction (Ivory)": {
      "id": 31434,
      "canonical_name": "Secret Instruction (Ivory)",
      "ignore": false
    },
    "Secret Instruction (Gryphon)": {
      "id": 31433,
      "canonical_name": "Secret Instruction (Gryphon)",
      "ignore": false
    },
    "Secret Instruction (Mirror)": {
      "id": 31436,
      "canonical_name": "Secret Instruction (Mirror)",
      "ignore": false
    }
  }
}
```

The total chance must be divided according to the desired rule. Example: `1%` total divided among four variants = `0.25%` for each one.

---

# 5. Generate the final build

```bat
python tibia_loot_pipeline.py build
```

Output:

```text
data/loots_final.json
```

Current rules:

- an item without an ID is removed;
- an item without a chance is removed;
- an ignored item is removed;
- collection errors become warnings;
- a monster without valid items still receives `status: "ready"`;
- a monster without valid items receives `loot: []`.

## `(Creature)` name normalization

During the build:

```text
Baby Dragon (Creature)
```

becomes:

```text
Baby Dragon
```

Example:

```json
{
  "monster": "Baby Dragon",
  "wiki_monster": "Baby Dragon (Creature)",
  "page_title": "Baby Dragon (Creature)"
}
```

- `monster`: name used to locate the server file;
- `wiki_monster`: original collected name;
- `page_title`: actual Wiki page title;
- `source_url`: source URL.

The outer JSON key may still be `"baby dragon (creature)"`; this does not affect `apply`.

## Build with fuzzy matching

```bat
python tibia_loot_pipeline.py build --fuzzy
```

```bat
python tibia_loot_pipeline.py build ^
  --fuzzy ^
  --fuzzy-cutoff 0.94
```

---

# Build summary

Example:

```json
{
  "total_monsters": 1000,
  "ready_monsters": 990,
  "ignored_monsters": 10,
  "monsters_with_empty_loot": 25,
  "total_loot_entries": 15000,
  "skipped_loot_entries": 120,
  "skipped_missing_id": 50,
  "skipped_missing_chance": 70,
  "collection_warnings": 16
}
```

- `total_monsters`: processed, non-ignored monsters;
- `ready_monsters`: monsters available for application;
- `ignored_monsters`: ignored monsters;
- `monsters_with_empty_loot`: monsters without valid loot;
- `total_loot_entries`: total valid loot entries;
- `skipped_loot_entries`: total removed items;
- `skipped_missing_id`: items removed because they had no ID;
- `skipped_missing_chance`: items removed because they had no chance;
- `collection_warnings`: monsters with collection errors.

Warnings do not block application.

---

# Chance conversion

```text
chance_canary = chance_percent × 1000
```

Examples:

```text
100%    -> 100000
85%     -> 85000
10.3%   -> 10300
1%      -> 1000
0.25%   -> 250
0.077%  -> 77
```

---

# 6. Simulate application

```bat
python tibia_loot_pipeline.py apply ^
  --monsters-dir "C:\path\to\data\monster" ^
  --dry-run
```

Output:

```text
reports/apply_dry_run.json
```

Possible statuses:

- `dry_run`: the file would be changed;
- `unchanged`: the file is already identical;
- `missing_file`: the file was not found;
- `skipped_not_ready`: the status is not `ready`.

If you see:

```text
changed=0 skipped=1 missing=0
```

the file was found, but no change was required.

---

# 7. Apply to a specific monster

Test:

```bat
python tibia_loot_pipeline.py apply ^
  --monsters-dir "C:\path\to\data\monster" ^
  --monster "Baby Dragon" ^
  --dry-run
```

Real application:

```bat
python tibia_loot_pipeline.py apply ^
  --monsters-dir "C:\path\to\data\monster" ^
  --monster "Baby Dragon"
```

`Baby Dragon (Creature)` is also accepted.

---

# 8. Apply to all monsters

```bat
python tibia_loot_pipeline.py apply ^
  --monsters-dir "C:\path\to\data\monster"
```

The program:

1. scans `.lua` files;
2. reads `Game.createMonsterType(...)`;
3. locates the monster using the `monster` field;
4. creates a backup;
5. replaces `monster.loot`;
6. saves a report.

---

# Backups

By default:

```text
backup_loot\YYYY-MM-DD_HH-MM-SS\
```

The relative folder structure is preserved.

Disable backups:

```bat
python tibia_loot_pipeline.py apply ^
  --monsters-dir "C:\path\to\data\monster" ^
  --no-backup
```

---

# How the Lua block is generated

Empty loot:

```lua
monster.loot = {}
```

Loot with items:

```lua
monster.loot = {
    { id = 3031, chance = 85000, maxCount = 14 }, -- Gold Coin
    { id = 3577, chance = 10000 }, -- Meat
}
```

`maxCount` is only included when greater than `1`.

If the block already exists, it is replaced. If it does not exist, it is inserted before `return mType` or appended to the end of the file.

---

# Quick lookup

```bat
python tibia_loot_pipeline.py loot Orc
```

```bat
python tibia_loot_pipeline.py loot "Dragon Lord"
```

Displays item, quantity, chance, Canary value, chance source, and kill count from the statistics block.

---

# Status

```bat
python tibia_loot_pipeline.py status
```

Checks:

```text
data/wiki_items_raw.json
data/wiki_loots_raw.json
data/corrections.json
data/loots_final.json
```

---

# Refresh data

```bat
python tibia_loot_pipeline.py collect-items --force
```

```bat
python tibia_loot_pipeline.py collect-loots ^
  --monsters-dir "C:\path\to\data\monster" ^
  --force
```

After changing only `corrections.json`, simply run:

```bat
python tibia_loot_pipeline.py build
```

---

# Item resolution methods

Possible `resolution` values:

- `manual`;
- `exact`;
- `alias`;
- `fuzzy`;
- `unresolved`.

`unresolved` means the item will be removed from the build.

---

# Removed items

Each monster may contain:

```json
"skipped_items": []
```

Reasons:

- `ignored_by_correction`;
- `ignored_by_resolution`;
- `missing_item_id`;
- `missing_chance`.

---

# Warnings

Each monster may contain:

```json
"warnings": []
```

Example:

```json
{
  "type": "monster_collection_error",
  "message": "Loot section not found"
}
```

Warnings do not prevent the monster from receiving `ready` status.

---

# Best practices

1. Run `review`.
2. Edit `corrections.json`.
3. Run `build`.
4. Use `--dry-run`.
5. Test with `--monster` first.
6. Review the reports.
7. Keep the server under Git version control.
8. Do not use `--no-backup` without version control.
9. Review monsters with `loot: []`.
10. Review `collection_warnings`.
11. Use `--fuzzy` only when necessary.
12. Do not add “next page” URLs to `ITEM_CATEGORIES`.

---

# Troubleshooting

## Incomplete category

Pagination uses `cmcontinue`. Use only the category name, without `?pagefrom=`.

## The item has a correction but still has no ID

The key must use the original collected name:

```json
"Dead Frog (Item)": {
  "id": 34237,
  "canonical_name": "Dead Frog",
  "ignore": false
}
```

## Monster appears with `(Creature)`

This is normal in `wiki_monster`. The field used by the server is `monster`.

## Dry-run shows `changed=0 skipped=1 missing=0`

The file was found, but it already matches the generated output.

## Monster ended up with empty loot

Review `skipped_items` and `warnings`.

## File not found

Confirm:

```lua
Game.createMonsterType("Exact Name")
```

## Invalid JSON

Check commas, quotation marks, braces, brackets, and use lowercase `true`/`false`.

---

# Current limitations

- a global correction resolves one name to one ID;
- multiple variants require monster-specific corrections;
- parsing depends on the current TibiaWiki structure;
- the pipeline does not validate IDs against `items.xml`;
- `min_count` remains in JSON, but the Lua renderer only uses `maxCount`;
- empty loot may replace the current loot with `monster.loot = {}`;
- fuzzy matching may associate the wrong item;
- `local_file` may be `null`, but `apply` tries to locate the file again.

---

# Safety

Always run this first:

```bat
python tibia_loot_pipeline.py apply ^
  --monsters-dir "C:\path\to\data\monster" ^
  --dry-run
```

Review `reports/apply_dry_run.json` before the real application.

---

# Responsibility

The program automates changes to server files. Review the results before using it in production.

TibiaWiki may change pages, categories, templates, and tables without notice, which may require parser updates.
