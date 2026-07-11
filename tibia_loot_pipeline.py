#!/usr/bin/env python3
from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

import requests
from bs4 import BeautifulSoup, Tag

API_URL = "https://tibia.fandom.com/api.php"
WIKI_URL = "https://tibia.fandom.com/wiki"
USER_AGENT = "TibiaLootPipeline/1.4 CleanMonsterNames"

DATA_DIR = Path("data")
REPORT_DIR = Path("reports")
BACKUP_DIR = Path("backup_loot")
RAW_ITEMS_FILE = DATA_DIR / "wiki_items_raw.json"
RAW_LOOTS_FILE = DATA_DIR / "wiki_loots_raw.json"
CORRECTIONS_FILE = DATA_DIR / "corrections.json"
FINAL_LOOTS_FILE = DATA_DIR / "loots_final.json"
CANARY_CHANCE_MAX = 100000

IGNORED_NAMES = {"empty", "nothing", "none"}

ITEM_CATEGORIES = [
    "Amulets_and_Necklaces", "Helmets", "Armors", "Legs", "Boots",
    "Shields", "Spellbooks", "Quivers", "Ammunition", "Axe_Weapons", "Club_Weapons",
    "Sword_Weapons", "Rods", "Wands", "Distance_Weapons", "Books",
    "Floor_Decorations", "Containers", "Contest_Prizes", "Fansite_Items",
    "Decorations", "Documents_and_Papers", "Dolls_and_Bears", "Furniture",
    "Kitchen_Tools", "Musical_Instruments", "Trophies", "Creature_Products",
    "Food", "Liquids", "Plants_and_Herbs", "Keys", "Light_Sources",
    "Painting_Equipment", "Rings", "Tools", "Taming_Items",
    "Diving_Equipment", "Clothing_Accessories", "Enchanted_Items",
    "Game_Tokens", "Valuables", "Magical_Items", "Metals", "Party_Items",
    "Blessing_Charms", "Quest_Items", "Rubbish", "Runes", "Others", "Household_Items",
    "Critical_Extra_Damage_Perk", "Defence_Perk", "Version_13.20.13560_Implementations",
    "Version_12.20.8834_Implementations", "Documents_and_Papers", "Plants_and_Herbs",
    "Version_14.12.95abf3_Implementations", "Version_9.80_Implementations", "Fist_Extra_Damage_Auto-Attack_Perk",
]

DEFAULT_CORRECTIONS = {
    "version": 1,
    "items": {
        "Ironworker": {"id": 8025, "canonical_name": "The Ironworker", "ignore": False},
        "Rusty Armor": {"id": 8894, "canonical_name": "Rusted Armor", "ignore": False},
        "Zaoan Monk Robe": {"id": 50259, "canonical_name": "Zaoan Monk Robe", "ignore": False},
        "Crystal Pedestal": {"ignore": True},
        "Music Sheet": {"ignore": True},
        "Watermelon Tourmaline": {"ignore": True},
    },
    "monsters": {
        "_example": {
            "ignore": False,
            "replace_all_loot": False,
            "loot": [
                {
                    "item": "Gold Coin",
                    "id": 3031,
                    "chance_percent": 85.0,
                    "max_count": 14,
                    "ignore": False,
                }
            ],
        }
    },
}


class PipelineError(RuntimeError):
    pass


@dataclass
class ApiClient:
    delay: float = 0.20
    timeout: int = 30
    retries: int = 3

    def __post_init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    def request(self, params: dict[str, Any]) -> dict[str, Any]:
        params = {"format": "json", "formatversion": "2", "origin": "*", **params}
        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                response = self.session.get(API_URL, params=params, timeout=self.timeout)
                response.raise_for_status()
                data = response.json()
                if "error" in data:
                    info = data["error"].get("info") or data["error"].get("code")
                    raise PipelineError(str(info))
                if self.delay:
                    time.sleep(self.delay)
                return data
            except (requests.RequestException, ValueError, PipelineError) as exc:
                last_error = exc
                if attempt + 1 < self.retries:
                    time.sleep(1 + attempt * 1.5)
        raise PipelineError(f"Falha na API: {last_error}")


def ensure_dirs() -> None:
    for directory in (DATA_DIR, REPORT_DIR, BACKUP_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def normalize_name(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return normalize_text(value).casefold()


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PipelineError(f"JSON inválido em {path}: {exc}") from exc


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def percent_to_canary(value: Any) -> int | None:
    if value is None:
        return None
    try:
        percent = float(str(value).replace("%", "").replace(",", ".").strip())
    except ValueError:
        return None
    percent = max(0.0, min(100.0, percent))
    return int(round(percent * 1000))


def parse_percent(value: str) -> float | None:
    match = re.search(r"(-?\d+(?:[.,]\d+)?)\s*%", value)
    if not match:
        return None
    return float(match.group(1).replace(",", "."))


def parse_quantity(value: str) -> tuple[int, int]:
    value = normalize_text(value)
    match = re.search(r"(\d+)\s*[-–]\s*(\d+)", value)
    if match:
        return max(1, int(match.group(1))), max(1, int(match.group(2)))
    match = re.search(r"\d+", value)
    if match:
        amount = max(1, int(match.group(0)))
        return amount, amount
    return 1, 1


def command_init(_: argparse.Namespace) -> int:
    ensure_dirs()
    if not CORRECTIONS_FILE.exists():
        save_json(CORRECTIONS_FILE, DEFAULT_CORRECTIONS)
        print(f"Criado: {CORRECTIONS_FILE}")
    else:
        print(f"Já existe: {CORRECTIONS_FILE}")
    return 0


# ------------------------------- ITEMS ------------------------------------
def normalize_category_input(category: str) -> str:
    """
    Aceita nome simples, Category:Nome ou URL completa.

    Exemplos aceitos:
        Version_12.20.8834_Implementations
        Category:Version_12.20.8834_Implementations
        https://tibia.fandom.com/wiki/Category:Version_12.20.8834_Implementations
        https://tibia.fandom.com/wiki/Category:Version_12.20.8834_Implementations?pagefrom=Nothing+%28Quest%29#mw-pages
    """

    value = normalize_text(category)

    if value.startswith(("http://", "https://")):
        parsed = urlparse(value)
        path = unquote(parsed.path)

        marker = "/wiki/"

        if marker in path:
            value = path.split(marker, 1)[1]
        else:
            value = path.rsplit("/", 1)[-1]

    # Remove query string e fragmento.
    value = value.split("?", 1)[0]
    value = value.split("#", 1)[0]

    value = unquote(value).replace("+", " ").strip()

    if value.startswith("Category:"):
        return value

    return f"Category:{value}"


def category_members(client: ApiClient, category: str) -> list[str]:
    """
    Coleta todas as páginas de uma categoria usando a paginação da API.

    O site usa `pagefrom` nos links HTML, mas a API usa `cmcontinue`.
    """

    category_title = normalize_category_input(category)

    titles: list[str] = []
    continuation: str | None = None
    batch_number = 0

    while True:
        batch_number += 1

        params: dict[str, Any] = {
            "action": "query",
            "list": "categorymembers",
            "cmtitle": category_title,
            "cmnamespace": 0,
            "cmtype": "page",
            "cmlimit": "max",
            "cmprop": "title|ids|type",
        }

        if continuation:
            params["cmcontinue"] = continuation

        data = client.request(params)

        members = data.get("query", {}).get("categorymembers", [])

        for member in members:
            title = normalize_text(str(member.get("title", "")))

            if title:
                titles.append(title)

        print(
            f"    página API {batch_number}: "
            f"{len(members)} registros "
            f"(total acumulado: {len(titles)})"
        )

        # Paginação atual da API MediaWiki.
        continuation = data.get("continue", {}).get("cmcontinue")

        # Compatibilidade com versões antigas.
        if not continuation:
            continuation = (
                data.get("query-continue", {})
                .get("categorymembers", {})
                .get("cmcontinue")
            )

        if not continuation:
            break

    return list(dict.fromkeys(titles))


def page_wikitext(client: ApiClient, page: str) -> tuple[str, str]:
    data = client.request({"action": "parse", "page": page, "prop": "wikitext", "redirects": 1})
    parsed = data.get("parse")
    if not parsed:
        raise PipelineError(f"Página não encontrada: {page}")
    wikitext = parsed.get("wikitext", "")
    if isinstance(wikitext, dict):
        wikitext = wikitext.get("*", "")
    return str(parsed.get("title") or page), str(wikitext)


def extract_ids(wikitext: str) -> list[int]:
    pattern = re.compile(
        r"(?im)^\s*\|\s*(?:item\s*ids?|item_ids?|object\s*ids?|objectids?|client\s*ids?|clientids?)\s*=\s*([^\n\r}]*)"
    )
    ids: list[int] = []
    for match in pattern.finditer(wikitext):
        raw = re.sub(r"<!--.*?-->", "", match.group(1), flags=re.S)
        for number in re.findall(r"(?<![\d.])\d{1,6}(?![\d.])", raw):
            value = int(number)
            if value > 0 and value not in ids:
                ids.append(value)
    return ids


def command_collect_items(args: argparse.Namespace) -> int:
    ensure_dirs()
    client = ApiClient(args.delay, args.timeout, args.retries)
    data = load_json(RAW_ITEMS_FILE, {
        "version": 1, "updated_at": None, "processed_categories": [], "items": {}, "errors": {}
    })
    items = data.setdefault("items", {})
    errors = data.setdefault("errors", {})
    processed = data.setdefault("processed_categories", [])
    titles: list[str] = []

    for category in args.category or ITEM_CATEGORIES:
        if category in processed and not args.force:
            print(f"Pulando categoria já coletada: {category}")
            continue
        print(f"Listando categoria: {category}")
        try:
            found = category_members(client, category)
            titles.extend(found)
            print(f"  {len(found)} páginas")
            if category not in processed:
                processed.append(category)
            save_json(RAW_ITEMS_FILE, data)
        except PipelineError as exc:
            print(f"  ERRO: {exc}")

    titles = list(dict.fromkeys(titles))
    for index, title in enumerate(titles, 1):
        key = normalize_name(title)
        if key in items and not args.force:
            print(f"[{index}/{len(titles)}] {title}: cache")
            continue
        try:
            page_title, wikitext = page_wikitext(client, title)
            object_ids = extract_ids(wikitext)
            items[key] = {
                "name": title, "page_title": page_title, "object_ids": object_ids,
                "primary_id": object_ids[0] if object_ids else None,
                "source_url": f"{WIKI_URL}/{page_title.replace(' ', '_')}",
                "collected_at": now_iso(),
            }
            if object_ids:
                errors.pop(key, None)
                print(f"[{index}/{len(titles)}] {title}: {object_ids}")
            else:
                errors[key] = {"name": title, "type": "missing_item_id"}
                print(f"[{index}/{len(titles)}] {title}: SEM ID")
        except PipelineError as exc:
            errors[key] = {"name": title, "type": "request_error", "message": str(exc)}
            print(f"[{index}/{len(titles)}] {title}: ERRO")
        if index % args.save_every == 0:
            data["updated_at"] = now_iso()
            save_json(RAW_ITEMS_FILE, data)

    data["updated_at"] = now_iso()
    save_json(RAW_ITEMS_FILE, data)
    print(f"Salvo: {RAW_ITEMS_FILE} | itens={len(items)} pendências={len(errors)}")
    return 0


# ------------------------------ MONSTERS ----------------------------------

MONSTER_PATTERN = re.compile(r"Game\.createMonsterType\(\s*[\"'](.+?)[\"']\s*\)")


def scan_monsters(directory: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in directory.rglob("*.lua"):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        match = MONSTER_PATTERN.search(text)
        if match:
            result[normalize_text(match.group(1))] = str(path.resolve())
    return result


def page_html(client: ApiClient, page: str) -> tuple[str, str]:
    data = client.request({"action": "parse", "page": page, "prop": "text", "redirects": 1})
    parsed = data.get("parse")
    if not parsed:
        raise PipelineError(f"Página não encontrada: {page}")
    body = parsed.get("text", "")
    if isinstance(body, dict):
        body = body.get("*", "")
    if not body:
        raise PipelineError(f"Página sem HTML: {page}")
    return str(parsed.get("title") or page), str(body)


def loot_section(page_title: str, body: str) -> str:
    soup = BeautifulSoup(body, "html.parser")
    heading: Tag | None = None
    for candidate in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        text = normalize_name(candidate.get_text(" ", strip=True))
        candidate_id = normalize_name(str(candidate.get("id", "")))
        headline = candidate.find(class_="mw-headline")
        headline_id = normalize_name(str(headline.get("id", ""))) if headline else ""
        if text in {"loot", "loot statistics", "loot statistic", "saque"} or text.startswith("loot") or candidate_id == "loot" or headline_id == "loot":
            heading = candidate
            break
    if heading is None:
        raise PipelineError(f"Seção Loot não encontrada: {page_title}")

    level = int(heading.name[1])
    start: Tag = heading
    if isinstance(heading.parent, Tag) and "mw-heading" in (heading.parent.get("class") or []):
        start = heading.parent

    parts: list[str] = []
    for sibling in start.next_siblings:
        if not isinstance(sibling, Tag):
            continue
        next_heading: Tag | None = None
        if sibling.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            next_heading = sibling
        else:
            next_heading = sibling.find(["h1", "h2", "h3", "h4", "h5", "h6"], recursive=False)
        if next_heading is not None and int(next_heading.name[1]) <= level:
            break
        parts.append(str(sibling))
    result = "".join(parts).strip()
    if not result:
        raise PipelineError(f"Seção Loot vazia: {page_title}")
    return result


def cell_text(cell: Tag) -> str:
    clone = BeautifulSoup(str(cell), "html.parser")
    for unwanted in clone.select("sup.reference,.mw-editsection,script,style,noscript"):
        unwanted.decompose()
    return normalize_text(clone.get_text(" ", strip=True))


def item_name_from_cell(cell: Tag) -> str:
    for link in cell.find_all("a"):
        title = normalize_text(str(link.get("title", "")))
        href = str(link.get("href", ""))
        if title and not title.lower().startswith(("file:", "update")) and (href.startswith("/wiki/") or "tibia.fandom.com/wiki/" in href):
            return title
    return cell_text(cell)


def column_index(headers: list[str], exact: set[str], contains: tuple[str, ...]) -> int | None:
    normalized = [normalize_name(value) for value in headers]
    for index, value in enumerate(normalized):
        if value in exact or any(part in value for part in contains):
            return index
    return None


def parse_loot(section: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(section, "html.parser")
    output: list[dict[str, Any]] = []
    for table_no, table in enumerate(soup.find_all("table"), 1):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        headers = [cell_text(cell) for cell in rows[0].find_all(["th", "td"], recursive=False)]
        item_col = column_index(headers, {"item", "items", "loot", "drop"}, ("item",))
        qty_col = column_index(headers, {"quantity", "amount", "count"}, ("quantity", "amount"))
        avg_col = column_index(headers, {"avg", "average"}, ("avg", "average"))
        chance_col = column_index(headers, {"%", "chance", "percentage"}, ("chance", "percentage"))
        if item_col is None:
            item_col = 1 if len(headers) >= 2 and not headers[0] else 0

        for row_no, row in enumerate(rows[1:], 1):
            cells = row.find_all(["th", "td"], recursive=False)
            if len(cells) <= item_col:
                continue
            name = item_name_from_cell(cells[item_col])
            if not name or normalize_name(name) in IGNORED_NAMES:
                continue
            values = [cell_text(cell) for cell in cells]
            quantity_text = values[qty_col] if qty_col is not None and qty_col < len(values) else "1"
            chance_text = values[chance_col] if chance_col is not None and chance_col < len(values) else ""
            average_text = values[avg_col] if avg_col is not None and avg_col < len(values) else ""
            minimum, maximum = parse_quantity(quantity_text)
            chance_percent = parse_percent(chance_text)
            output.append({
                "item": name, "item_key": normalize_name(name),
                "quantity_text": quantity_text, "min_count": minimum, "max_count": maximum,
                "average_text": average_text, "chance_text": chance_text,
                "chance_percent": chance_percent, "chance_canary": percent_to_canary(chance_percent),
                "source_table": table_no, "source_row": row_no,
            })
    return output



# -------------------------- LOOT STATISTICS -------------------------------

def parse_integer(value: str) -> int | None:
    match = re.search(r"\d[\d.,]*", value)
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(0))
    return int(digits) if digits else None


def statistics_context_before_table(table: Tag) -> str:
    parts: list[str] = []
    current = table.previous_sibling
    examined = 0
    while current is not None and examined < 20:
        if isinstance(current, Tag):
            if current.name == "table" or current.find("table") is not None:
                break
            value = normalize_text(current.get_text(" ", strip=True))
            if value:
                parts.append(value)
            if any(re.search(r"\b\d[\d.,]*\s+kills?\b", part, re.I) for part in parts) and len(parts) >= 3:
                break
        current = current.previous_sibling
        examined += 1

    if not any(re.search(r"\b\d[\d.,]*\s+kills?\b", part, re.I) for part in parts):
        for previous in table.find_all_previous(["p", "div"], limit=12):
            value = normalize_text(previous.get_text(" ", strip=True))
            if value:
                parts.append(value)
            if re.search(r"\b\d[\d.,]*\s+kills?\b", value, re.I):
                break
    return " | ".join(reversed(parts))


def parse_statistics_table(table: Tag, table_number: int) -> dict[str, Any] | None:
    rows = table.find_all("tr")
    if len(rows) < 2:
        return None

    headers = [cell_text(cell) for cell in rows[0].find_all(["th", "td"], recursive=False)]
    item_col = column_index(headers, {"item", "items"}, ("item",))
    amount_col = column_index(headers, {"amount", "quantity"}, ("amount", "quantity"))
    percentage_col = column_index(headers, {"percentage", "%", "chance"}, ("percentage", "chance"))
    times_col = column_index(headers, {"times"}, ("times",))
    total_amount_col = column_index(headers, {"total amount"}, ("total amount",))
    average_col = column_index(headers, {"average", "avg"}, ("average",))

    if item_col is None or percentage_col is None:
        return None

    context = statistics_context_before_table(table)
    kills_match = re.search(r"\b(\d[\d.,]*)\s+kills?\b", context, re.I)
    kills = parse_integer(kills_match.group(1)) if kills_match else None
    update_match = re.search(r"Statistics made after\s+(.+?)(?:\||Average loot value|$)", context, re.I)
    period_label = normalize_text(update_match.group(1)) if update_match else None

    entries: list[dict[str, Any]] = []
    for row_number, row in enumerate(rows[1:], start=1):
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) <= max(item_col, percentage_col):
            continue
        values = [cell_text(cell) for cell in cells]
        item_name = item_name_from_cell(cells[item_col])
        if not item_name or normalize_name(item_name) in IGNORED_NAMES:
            continue

        percentage_text = values[percentage_col] if percentage_col < len(values) else ""
        chance_percent = parse_percent(percentage_text)
        if chance_percent is None:
            continue

        amount_text = values[amount_col] if amount_col is not None and amount_col < len(values) else "1"
        minimum, maximum = parse_quantity(amount_text)
        times = parse_integer(values[times_col]) if times_col is not None and times_col < len(values) else None
        total_amount = parse_integer(values[total_amount_col]) if total_amount_col is not None and total_amount_col < len(values) else None
        average = values[average_col] if average_col is not None and average_col < len(values) else ""

        entries.append({
            "item": item_name,
            "item_key": normalize_name(item_name),
            "amount_text": amount_text,
            "min_count": minimum,
            "max_count": maximum,
            "percentage_text": percentage_text,
            "chance_percent": chance_percent,
            "chance_canary": percent_to_canary(chance_percent),
            "times": times,
            "total_amount": total_amount,
            "average_text": average,
            "table_number": table_number,
            "row_number": row_number,
            "period_label": period_label,
            "kills": kills,
        })

    if not entries:
        return None
    return {
        "table_number": table_number,
        "period_label": period_label,
        "kills": kills,
        "context": context,
        "entries": entries,
    }


def parse_loot_statistics(body: str) -> dict[str, Any]:
    soup = BeautifulSoup(body, "html.parser")
    blocks: list[dict[str, Any]] = []
    for table_number, table in enumerate(soup.find_all("table"), start=1):
        block = parse_statistics_table(table, table_number)
        if block:
            blocks.append(block)

    candidates: dict[str, list[dict[str, Any]]] = {}
    for block in blocks:
        for entry in block["entries"]:
            candidates.setdefault(entry["item_key"], []).append(entry)

    selected: dict[str, dict[str, Any]] = {}
    for item_key, entries in candidates.items():
        best = max(entries, key=lambda entry: (
            entry.get("kills") if entry.get("kills") is not None else -1,
            -int(entry.get("table_number", 0)),
        ))
        selected[item_key] = {
            **best,
            "alternatives": [
                {
                    "chance_percent": entry["chance_percent"],
                    "chance_canary": entry["chance_canary"],
                    "kills": entry.get("kills"),
                    "period_label": entry.get("period_label"),
                    "table_number": entry.get("table_number"),
                }
                for entry in entries
            ],
        }
    return {"blocks": blocks, "selected_by_item": selected}


def query_loot_statistics(client: ApiClient, monster: str) -> dict[str, Any]:
    statistics_page = f"Loot Statistics:{monster}"
    try:
        title, body = page_html(client, statistics_page)
        parsed = parse_loot_statistics(body)
        return {
            "status": "ok",
            "page_title": title,
            "source_url": f"{WIKI_URL}/{title.replace(' ', '_')}",
            "blocks": parsed["blocks"],
            "selected_by_item": parsed["selected_by_item"],
            "error": None,
        }
    except PipelineError as exc:
        return {
            "status": "error",
            "page_title": statistics_page,
            "source_url": f"{WIKI_URL}/{statistics_page.replace(' ', '_')}",
            "blocks": [],
            "selected_by_item": {},
            "error": str(exc),
        }


def merge_statistics_chances(main_loot: list[dict[str, Any]], statistics: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    selected = statistics.get("selected_by_item", {})
    merged: list[dict[str, Any]] = []
    filled = 0
    for original in main_loot:
        item = dict(original)
        item_key = normalize_name(str(item.get("item", "")))
        stat = selected.get(item_key)
        if item.get("chance_canary") is None and stat:
            item["chance_percent"] = stat["chance_percent"]
            item["chance_canary"] = stat["chance_canary"]
            item["chance_text"] = stat["percentage_text"]
            item["chance_source"] = "loot_statistics"
            item["statistics_kills"] = stat.get("kills")
            item["statistics_period"] = stat.get("period_label")
            item["statistics_table"] = stat.get("table_number")
            item["statistics_alternatives"] = stat.get("alternatives", [])
            item["statistics_amount_text"] = stat.get("amount_text")
            item["statistics_max_count"] = stat.get("max_count")
            filled += 1
        else:
            item["chance_source"] = "main_page" if item.get("chance_canary") is not None else "missing"
        merged.append(item)
    return merged, filled

def query_loot(client: ApiClient, monster: str) -> dict[str, Any]:
    errors: list[str] = []
    for candidate in (monster, f"{monster} (Creature)"):
        try:
            title, body = page_html(client, candidate)
            main_loot = parse_loot(loot_section(title, body))
            statistics = query_loot_statistics(client, monster)
            loot, chances_filled = merge_statistics_chances(main_loot, statistics)
            return {
                "monster": monster,
                "page_title": title,
                "status": "ok",
                "error": None,
                "source_url": f"{WIKI_URL}/{title.replace(' ', '_')}",
                "collected_at": now_iso(),
                "loot": loot,
                "loot_statistics": {
                    "status": statistics.get("status"),
                    "page_title": statistics.get("page_title"),
                    "source_url": statistics.get("source_url"),
                    "error": statistics.get("error"),
                    "blocks_found": len(statistics.get("blocks", [])),
                    "chances_filled": chances_filled,
                    "blocks": statistics.get("blocks", []),
                },
            }
        except PipelineError as exc:
            errors.append(f"{candidate}: {exc}")
    return {
        "monster": monster,
        "page_title": None,
        "status": "error",
        "error": " | ".join(errors),
        "loot": [],
        "collected_at": now_iso(),
        "loot_statistics": {"status": "not_processed", "blocks_found": 0, "chances_filled": 0, "blocks": []},
    }

def command_collect_loots(args: argparse.Namespace) -> int:
    ensure_dirs()
    client = ApiClient(args.delay, args.timeout, args.retries)
    data = load_json(RAW_LOOTS_FILE, {"version": 1, "updated_at": None, "monsters": {}})
    stored = data.setdefault("monsters", {})
    names: list[str] = []
    local_files: dict[str, str] = {}

    if args.monster:
        names.extend(args.monster)
    if args.monsters_dir:
        directory = Path(args.monsters_dir)
        if not directory.exists():
            raise PipelineError(f"Diretório não encontrado: {directory}")
        local_files = scan_monsters(directory)
        names.extend(local_files.keys())
        print(f"Monstros locais encontrados: {len(local_files)}")
    if args.all_wiki:
        found = category_members(client, args.creature_category)
        names.extend(found)
        print(f"Monstros encontrados na categoria: {len(found)}")

    names = list(dict.fromkeys(normalize_text(name) for name in names if normalize_text(name)))
    if not names:
        raise PipelineError("Use --monsters-dir, --monster ou --all-wiki")

    for index, name in enumerate(names, 1):
        key = normalize_name(name)
        if key in stored and not args.force:
            print(f"[{index}/{len(names)}] {name}: cache")
            continue
        print(f"[{index}/{len(names)}] {name}: consultando")
        result = query_loot(client, name)
        if name in local_files:
            result["local_file"] = local_files[name]
        stored[key] = result
        stats_info = result.get("loot_statistics", {})
        print(f"  status={result['status']} loot={len(result['loot'])} statistics_blocks={stats_info.get('blocks_found', 0)} chances_filled={stats_info.get('chances_filled', 0)}")
        if index % args.save_every == 0:
            data["updated_at"] = now_iso()
            save_json(RAW_LOOTS_FILE, data)

    data["updated_at"] = now_iso()
    save_json(RAW_LOOTS_FILE, data)
    print(f"Salvo: {RAW_LOOTS_FILE}")
    return 0


# ---------------------------- REVIEW / BUILD -------------------------------

def corrections() -> dict[str, Any]:
    data = load_json(CORRECTIONS_FILE, DEFAULT_CORRECTIONS)
    data.setdefault("items", {})
    data.setdefault("monsters", {})
    return data


def normalized_map(values: dict[str, Any]) -> dict[str, Any]:
    return {normalize_name(key): value for key, value in values.items()}


def item_lookup(raw_items: dict[str, Any]) -> dict[str, Any]:
    lookup: dict[str, Any] = {}
    for key, entry in raw_items.get("items", {}).items():
        for name in (key, entry.get("name", ""), entry.get("page_title", "")):
            normalized = normalize_name(str(name))
            if normalized:
                lookup[normalized] = entry
    return lookup


def resolve_item(name: str, lookup: dict[str, Any], item_fixes: dict[str, Any], fuzzy: bool, cutoff: float, manual_id: Any = None) -> dict[str, Any]:
    key = normalize_name(name)
    fix = item_fixes.get(key, {})
    if fix.get("ignore") is True:
        return {"status": "ignored"}
    candidate_id = manual_id if manual_id is not None else fix.get("id")
    if candidate_id is not None:
        try:
            candidate_id = int(candidate_id)
        except (TypeError, ValueError):
            candidate_id = 0
        if candidate_id > 0:
            return {"status": "resolved", "id": candidate_id, "name": fix.get("canonical_name") or name, "resolution": "manual"}
    alias = fix.get("alias")
    search_key = normalize_name(str(alias)) if alias else key
    entry = lookup.get(search_key)
    if entry:
        ids = entry.get("object_ids") or []
        item_id = entry.get("primary_id") or (ids[0] if ids else None)
        if item_id:
            return {"status": "resolved", "id": int(item_id), "name": entry.get("page_title") or entry.get("name") or name, "resolution": "alias" if alias else "exact"}
    if fuzzy:
        matches = difflib.get_close_matches(search_key, lookup.keys(), n=1, cutoff=cutoff)
        if matches:
            entry = lookup[matches[0]]
            ids = entry.get("object_ids") or []
            item_id = entry.get("primary_id") or (ids[0] if ids else None)
            if item_id:
                return {"status": "resolved", "id": int(item_id), "name": entry.get("page_title") or name, "resolution": "fuzzy", "matched": matches[0]}
    return {"status": "missing_id", "id": None, "name": name, "resolution": "unresolved"}


def clean_monster_name(name: str) -> str:
    """
    Remove somente o sufixo final usado pela TibiaWiki para desambiguação.

    Exemplo:
        Baby Dragon (Creature) -> Baby Dragon

    Outros parênteses que façam parte do nome são preservados.
    """
    cleaned = re.sub(
        r"\s*\(Creature\)\s*$",
        "",
        normalize_text(name),
        flags=re.IGNORECASE,
    )
    return normalize_text(cleaned)


def monster_fix(all_fixes: dict[str, Any], monster: str) -> dict[str, Any]:
    """
    Procura a correção pelo nome original e também pelo nome sem (Creature).
    """
    fixes = normalized_map(all_fixes.get("monsters", {}))

    original_key = normalize_name(monster)
    if original_key in fixes:
        return fixes[original_key]

    cleaned_key = normalize_name(clean_monster_name(monster))
    return fixes.get(cleaned_key, {})


def merge_manual_loot(collected: list[dict[str, Any]], fix: dict[str, Any]) -> list[dict[str, Any]]:
    manual = fix.get("loot")
    if not isinstance(manual, list):
        return [dict(item) for item in collected]
    result = [] if fix.get("replace_all_loot") is True else [dict(item) for item in collected]
    by_key = {normalize_name(str(item.get("item", ""))): index for index, item in enumerate(result)}
    for entry in manual:
        if not isinstance(entry, dict):
            continue
        name = normalize_text(str(entry.get("item", "")))
        if not name:
            continue
        key = normalize_name(name)
        if entry.get("ignore") is True:
            result = [item for item in result if normalize_name(str(item.get("item", ""))) != key]
            by_key = {normalize_name(str(item.get("item", ""))): index for index, item in enumerate(result)}
            continue
        new_entry = {
            "item": name, "item_key": key, "min_count": max(1, int(entry.get("min_count", 1))),
            "max_count": max(1, int(entry.get("max_count", 1))),
            "chance_percent": entry.get("chance_percent"), "chance_canary": entry.get("chance_canary"),
            "manual_id": entry.get("id"), "manual_override": True,
        }
        if new_entry["chance_canary"] is None:
            new_entry["chance_canary"] = percent_to_canary(new_entry["chance_percent"])
        if key in by_key:
            current = dict(result[by_key[key]])
            current.update({k: v for k, v in new_entry.items() if v is not None})
            result[by_key[key]] = current
        else:
            result.append(new_entry)
            by_key[key] = len(result) - 1
    return result


def command_review(args: argparse.Namespace) -> int:
    ensure_dirs()
    raw_items = load_json(RAW_ITEMS_FILE, {"items": {}})
    raw_loots = load_json(RAW_LOOTS_FILE, {"monsters": {}})
    all_fixes = corrections()
    lookup = item_lookup(raw_items)
    item_fixes = normalized_map(all_fixes.get("items", {}))
    missing_items: dict[str, Any] = {}
    missing_chances: list[dict[str, Any]] = []
    failed_monsters: list[dict[str, Any]] = []

    for monster_entry in raw_loots.get("monsters", {}).values():
        monster = str(monster_entry.get("monster", ""))
        if monster_entry.get("status") != "ok":
            failed_monsters.append({"monster": monster, "error": monster_entry.get("error")})
            continue
        for item in monster_entry.get("loot", []):
            name = str(item.get("item", ""))
            if item_fixes.get(normalize_name(name), {}).get("ignore") is True:
                continue
            resolved = resolve_item(name, lookup, item_fixes, args.fuzzy, args.fuzzy_cutoff)
            if resolved["status"] == "missing_id":
                key = normalize_name(name)
                row = missing_items.setdefault(key, {"item": name, "used_by_monsters": [], "suggested_correction": {"id": None, "canonical_name": name, "alias": None, "ignore": False}})
                if monster not in row["used_by_monsters"]:
                    row["used_by_monsters"].append(monster)
            if item.get("chance_canary") is None:
                missing_chances.append({"monster": monster, "item": name, "chance_text": item.get("chance_text"), "suggested_correction": {"chance_percent": None, "max_count": item.get("max_count", 1)}})

    report = {
        "generated_at": now_iso(),
        "summary": {"missing_item_ids": len(missing_items), "missing_chances": len(missing_chances), "failed_monsters": len(failed_monsters)},
        "missing_items": list(missing_items.values()), "missing_chances": missing_chances, "failed_monsters": failed_monsters,
    }
    path = REPORT_DIR / "review_pending.json"
    save_json(path, report)
    print(f"Salvo: {path}")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return 0


def command_build(args: argparse.Namespace) -> int:
    """
    Gera o JSON final usando somente entradas de loot válidas.

    Regras:
      - item sem ID: removido;
      - item sem chance: removido;
      - item ignorado: removido;
      - erro na coleta: registrado como aviso, mas não bloqueia o monstro;
      - monstro sem nenhum item válido: status ready com loot vazio.
    """
    ensure_dirs()
    raw_items = load_json(RAW_ITEMS_FILE, {"items": {}})
    raw_loots = load_json(RAW_LOOTS_FILE, {"monsters": {}})
    all_fixes = corrections()
    lookup = item_lookup(raw_items)
    item_fixes = normalized_map(all_fixes.get("items", {}))

    output = {
        "version": 1,
        "generated_at": now_iso(),
        "chance_scale": CANARY_CHANCE_MAX,
        "monsters": {},
        "summary": {
            "total_monsters": 0,
            "ready_monsters": 0,
            "ignored_monsters": 0,
            "monsters_with_empty_loot": 0,
            "total_loot_entries": 0,
            "skipped_loot_entries": 0,
            "skipped_missing_id": 0,
            "skipped_missing_chance": 0,
            "collection_warnings": 0,
        },
    }

    for monster_key, entry in raw_loots.get("monsters", {}).items():
        wiki_monster = str(entry.get("monster", monster_key))
        monster = clean_monster_name(wiki_monster)
        fix = monster_fix(all_fixes, wiki_monster)

        if fix.get("ignore") is True:
            output["monsters"][monster_key] = {
                "monster": monster,
                "wiki_monster": wiki_monster if wiki_monster != monster else None,
                "status": "ignored",
                "page_title": entry.get("page_title"),
                "source_url": entry.get("source_url"),
                "local_file": entry.get("local_file"),
                "loot": [],
                "skipped_items": [],
                "warnings": [],
            }
            output["summary"]["ignored_monsters"] += 1
            continue

        loot_source = merge_manual_loot(entry.get("loot", []), fix)
        final_loot: list[dict[str, Any]] = []
        skipped_items: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        for item in loot_source:
            name = normalize_text(str(item.get("item", "")))

            if not name or normalize_name(name) in IGNORED_NAMES:
                continue

            item_fix = item_fixes.get(normalize_name(name), {})

            if item_fix.get("ignore") is True:
                skipped_items.append({
                    "item": name,
                    "reason": "ignored_by_correction",
                })
                output["summary"]["skipped_loot_entries"] += 1
                continue

            corrected = dict(item)

            if item_fix.get("canonical_name"):
                corrected["item"] = str(item_fix["canonical_name"])

            if item_fix.get("chance_canary") is not None:
                corrected["chance_canary"] = int(item_fix["chance_canary"])
            elif item_fix.get("chance_percent") is not None:
                corrected["chance_canary"] = percent_to_canary(
                    item_fix["chance_percent"]
                )

            if item_fix.get("min_count") is not None:
                corrected["min_count"] = max(1, int(item_fix["min_count"]))

            if item_fix.get("max_count") is not None:
                corrected["max_count"] = max(1, int(item_fix["max_count"]))

            # Resolve usando o nome original coletado.
            # O canonical_name serve apenas para o nome final exibido;
            # ele não deve substituir a chave usada para localizar a correção.
            manual_id = corrected.get("manual_id")

            if manual_id is None:
                manual_id = item_fix.get("id")

            resolved = resolve_item(
                name,
                lookup,
                item_fixes,
                args.fuzzy,
                args.fuzzy_cutoff,
                manual_id,
            )

            if resolved["status"] == "ignored":
                skipped_items.append({
                    "item": name,
                    "reason": "ignored_by_resolution",
                })
                output["summary"]["skipped_loot_entries"] += 1
                continue

            if resolved["status"] != "resolved" or not resolved.get("id"):
                skipped_items.append({
                    "item": name,
                    "reason": "missing_item_id",
                    "resolution": resolved.get("resolution"),
                })
                output["summary"]["skipped_loot_entries"] += 1
                output["summary"]["skipped_missing_id"] += 1
                continue

            chance = corrected.get("chance_canary")

            if chance is None:
                skipped_items.append({
                    "item": name,
                    "reason": "missing_chance",
                    "chance_text": corrected.get("chance_text"),
                })
                output["summary"]["skipped_loot_entries"] += 1
                output["summary"]["skipped_missing_chance"] += 1
                continue

            chance = max(0, min(CANARY_CHANCE_MAX, int(chance)))

            final_loot.append({
                "id": int(resolved["id"]),
                "item": resolved.get("name") or name,
                "wiki_item": name,
                "chance": chance,
                "chance_percent": chance / 1000.0,
                "min_count": max(1, int(corrected.get("min_count", 1))),
                "max_count": max(1, int(corrected.get("max_count", 1))),
                "resolution": resolved.get("resolution"),
            })

        if entry.get("status") != "ok" and not fix.get("replace_all_loot"):
            warnings.append({
                "type": "monster_collection_error",
                "message": entry.get("error"),
            })
            output["summary"]["collection_warnings"] += 1

        output["monsters"][monster_key] = {
            "monster": monster,
            "wiki_monster": wiki_monster if wiki_monster != monster else None,
            "status": "ready",
            "page_title": entry.get("page_title"),
            "source_url": entry.get("source_url"),
            "local_file": entry.get("local_file"),
            "loot": final_loot,
            "skipped_items": skipped_items,
            "warnings": warnings,
        }

        output["summary"]["total_monsters"] += 1
        output["summary"]["ready_monsters"] += 1
        output["summary"]["total_loot_entries"] += len(final_loot)

        if not final_loot:
            output["summary"]["monsters_with_empty_loot"] += 1

    save_json(FINAL_LOOTS_FILE, output)

    print(f"Salvo: {FINAL_LOOTS_FILE}")
    print(json.dumps(output["summary"], ensure_ascii=False, indent=2))
    return 0


# ------------------------------- APPLY ------------------------------------

def matching_brace(text: str, opening: int) -> int | None:
    depth = 0
    single = False
    double = False
    escaped = False
    index = opening
    while index < len(text):
        ch = text[index]
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if escaped:
            escaped = False
            index += 1
            continue
        if ch == "\\" and (single or double):
            escaped = True
            index += 1
            continue
        if not double and ch == "'":
            single = not single
            index += 1
            continue
        if not single and ch == '"':
            double = not double
            index += 1
            continue
        if not single and not double:
            if ch == "-" and nxt == "-":
                end = text.find("\n", index)
                if end == -1:
                    return None
                index = end + 1
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return index
        index += 1
    return None


def loot_block_location(text: str) -> tuple[int, int] | None:
    match = re.search(r"\bmonster\.loot\s*=\s*\{", text)
    if not match:
        return None
    opening = text.find("{", match.start())
    closing = matching_brace(text, opening)
    if closing is None:
        raise PipelineError("Bloco monster.loot inválido")
    end = closing + 1
    while end < len(text) and text[end] in " \t\r\n":
        if text[end] == "\n":
            end += 1
            break
        end += 1
    return match.start(), end


def render_loot(loot: list[dict[str, Any]]) -> str:
    if not loot:
        return "monster.loot = {}\n"
    lines = ["monster.loot = {"]
    for item in loot:
        fields = [f"id = {int(item['id'])}", f"chance = {int(item['chance'])}"]
        max_count = max(1, int(item.get("max_count", 1)))
        if max_count > 1:
            fields.append(f"maxCount = {max_count}")
        lines.append(f"\t{{ {', '.join(fields)} }}, -- {item.get('item') or item['id']}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def replace_loot(text: str, block: str) -> str:
    location = loot_block_location(text)
    if location:
        start, end = location
        return text[:start] + block + text[end:]
    match = re.search(r"(?m)^\s*return\s+mType\s*$", text)
    if match:
        return text[:match.start()].rstrip() + "\n\n" + block + "\n" + text[match.start():]
    return text.rstrip() + "\n\n" + block


def command_apply(args: argparse.Namespace) -> int:
    ensure_dirs()
    final = load_json(FINAL_LOOTS_FILE, None)
    if not final:
        raise PipelineError("Execute build primeiro")
    directory = Path(args.monsters_dir)
    if not directory.exists():
        raise PipelineError(f"Diretório não encontrado: {directory}")
    files = {normalize_name(name): Path(path) for name, path in scan_monsters(directory).items()}
    changed = skipped = missing = 0
    rows: list[dict[str, Any]] = []
    backup_root = BACKUP_DIR / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")

    for key, entry in final.get("monsters", {}).items():
        monster = str(entry.get("monster", key))
        if args.monster:
            requested_monster = normalize_name(
                clean_monster_name(args.monster)
            )

            current_monster = normalize_name(
                clean_monster_name(monster)
            )

            if current_monster != requested_monster:
                continue
        if entry.get("status") != "ready":
            skipped += 1
            rows.append({"monster": monster, "status": "skipped_not_ready"})
            continue
        path = files.get(normalize_name(monster))
        if path is None:
            stored = entry.get("local_file")
            if stored and Path(stored).exists():
                path = Path(stored)
        if path is None or not path.exists():
            missing += 1
            rows.append({"monster": monster, "status": "missing_file"})
            continue
        original = path.read_text(encoding="utf-8")
        updated = replace_loot(original, render_loot(entry.get("loot", [])))
        if updated == original:
            skipped += 1
            rows.append({"monster": monster, "file": str(path), "status": "unchanged"})
            continue
        if args.dry_run:
            changed += 1
            print(f"Alteraria: {path}")
            rows.append({"monster": monster, "file": str(path), "status": "dry_run"})
            continue
        backup = None
        if not args.no_backup:
            relative = path.resolve().relative_to(directory.resolve())
            backup = backup_root / relative
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup)
        path.write_text(updated, encoding="utf-8")
        changed += 1
        print(f"Atualizado: {path}")
        rows.append({"monster": monster, "file": str(path), "backup": str(backup) if backup else None, "status": "updated"})

    report = REPORT_DIR / ("apply_dry_run.json" if args.dry_run else "apply_result.json")
    save_json(report, {"generated_at": now_iso(), "changed": changed, "skipped": skipped, "missing": missing, "entries": rows})
    print(f"Resumo: changed={changed} skipped={skipped} missing={missing}")
    print(f"Relatório: {report}")
    return 0


# ------------------------------- EXTRA ------------------------------------

def command_loot(args: argparse.Namespace) -> int:
    client = ApiClient(args.delay, args.timeout, args.retries)
    monster = " ".join(args.monster).strip()
    result = query_loot(client, monster)
    if result["status"] != "ok":
        print(result["error"], file=sys.stderr)
        return 1
    print(f"LOOT: {monster}")
    print(f"{'Item':31} {'Quantidade':11} {'Chance':10} {'Canary':8} {'Origem':18} {'Kills':8}")
    print("-" * 96)
    for item in result["loot"]:
        source = item.get("chance_source", "-")
        kills = item.get("statistics_kills")
        print(
            f"{item['item'][:31]:31} "
            f"{item['quantity_text'][:11]:11} "
            f"{(item['chance_text'] or '-')[:10]:10} "
            f"{str(item['chance_canary'] if item['chance_canary'] is not None else '-'):8} "
            f"{source[:18]:18} "
            f"{str(kills if kills is not None else '-'):8}"
        )
    stats_info = result.get("loot_statistics", {})
    print(f"\nLoot Statistics: blocos={stats_info.get('blocks_found', 0)}, chances preenchidas={stats_info.get('chances_filled', 0)}")
    return 0


def command_status(_: argparse.Namespace) -> int:
    for path in (RAW_ITEMS_FILE, RAW_LOOTS_FILE, CORRECTIONS_FILE, FINAL_LOOTS_FILE):
        print(f"{'OK' if path.exists() else 'AUSENTE'}: {path}")
    if FINAL_LOOTS_FILE.exists():
        print(json.dumps(load_json(FINAL_LOOTS_FILE, {}).get("summary", {}), ensure_ascii=False, indent=2))
    return 0


def add_http(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--delay", type=float, default=0.20)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--retries", type=int, default=3)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Pipeline de loot TibiaWiki -> JSON -> Canary Lua")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init")
    p.set_defaults(handler=command_init)

    p = sub.add_parser("collect-items")
    p.add_argument("--category", action="append")
    p.add_argument("--force", action="store_true")
    p.add_argument("--save-every", type=int, default=25)
    add_http(p)
    p.set_defaults(handler=command_collect_items)

    p = sub.add_parser("collect-loots")
    p.add_argument("--monsters-dir")
    p.add_argument("--monster", action="append")
    p.add_argument("--all-wiki", action="store_true")
    p.add_argument("--creature-category", default="Creatures")
    p.add_argument("--force", action="store_true")
    p.add_argument("--save-every", type=int, default=10)
    add_http(p)
    p.set_defaults(handler=command_collect_loots)

    p = sub.add_parser("review")
    p.add_argument("--fuzzy", action="store_true")
    p.add_argument("--fuzzy-cutoff", type=float, default=0.94)
    p.set_defaults(handler=command_review)

    p = sub.add_parser("build")
    p.add_argument("--fuzzy", action="store_true")
    p.add_argument("--fuzzy-cutoff", type=float, default=0.94)
    p.set_defaults(handler=command_build)

    p = sub.add_parser("apply")
    p.add_argument("--monsters-dir", required=True)
    p.add_argument("--monster")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-backup", action="store_true")
    p.set_defaults(handler=command_apply)

    p = sub.add_parser("loot")
    p.add_argument("monster", nargs="+")
    add_http(p)
    p.set_defaults(handler=command_loot)

    p = sub.add_parser("status")
    p.set_defaults(handler=command_status)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return int(args.handler(args))
    except PipelineError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Operação cancelada.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
