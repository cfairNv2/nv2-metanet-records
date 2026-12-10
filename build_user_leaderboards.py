"""Build compact user-level leaderboard summaries from Nv2 Stats.xlsx."""

from __future__ import annotations

import json
import math
import subprocess
from collections import Counter
from pathlib import Path

from openpyxl import load_workbook
from update_site_metadata import update_last_updated


ROOT = Path(__file__).resolve().parent
WORKBOOK_PATH = ROOT / "Nv2 Stats.xlsx"
OUTPUT_PATH = ROOT / "site" / "user_leaderboards.json"
DETAILS_OUTPUT_PATH = ROOT / "site" / "user_level_details.json"
METADATA_OUTPUT_PATH = ROOT / "site" / "site_metadata.json"
PLACEMENT_OUTPUT_DIR = ROOT / "site" / "user-placements"
PLACEMENT_SHARD_COUNT = 64
PLACEMENT_OUTPUT_PATHS = tuple(PLACEMENT_OUTPUT_DIR / f"{index:02x}.json" for index in range(PLACEMENT_SHARD_COUNT))
SHEET_NAME = "Level Data"


def placement_shard(player_key: str) -> int:
    # Keep in sync with the website and the daily updater.
    shard = 0
    for byte in player_key.encode("utf-8"):
        shard = (shard * 31 + byte) % PLACEMENT_SHARD_COUNT
    return shard


def clean_name(value: object) -> str:
    return "" if value is None else str(value).strip()


def numeric_frame(value: object) -> int | float | None:
    if value is None or isinstance(value, bool) or str(value).strip() == "":
        return None
    try:
        frame = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(frame):
        return None
    return int(frame) if frame.is_integer() else frame


def export() -> tuple[int, int, int, int, str]:
    workbook = load_workbook(WORKBOOK_PATH, read_only=True, data_only=True)
    stats: dict[str, dict[str, object]] = {}
    seen_levels: set[int] = set()
    duplicate_levels = 0

    try:
        sheet = workbook[SHEET_NAME]
        for row in sheet.iter_rows(min_row=2, min_col=1, max_col=21, values_only=True):
            raw_level = row[0]
            if raw_level is None or str(raw_level).strip() == "":
                continue
            try:
                level_id = int(raw_level)
            except (TypeError, ValueError):
                continue
            if level_id < 1000:
                continue
            if level_id in seen_levels:
                duplicate_levels += 1
                continue
            seen_levels.add(level_id)

            # B, D, ..., T contain the names for places 0 through 9.
            # S is checked only for blankness for the Elite Levels rule.
            names = [clean_name(row[1 + place * 2]) for place in range(10)]
            score9_is_blank = row[18] is None or str(row[18]).strip() == ""
            second_place_is_blank = names[1] == ""
            zero_frames = numeric_frame(row[2])
            first_frames = None if second_place_is_blank else numeric_frame(row[4])
            zeroes_gap = zero_frames - first_frames if zero_frames is not None and first_frames is not None else None

            # Count each player once per level if a malformed row repeats a name.
            ranks_for_level: dict[str, tuple[str, int]] = {}
            for place, name in enumerate(names):
                if not name:
                    continue
                key = name.casefold()
                current = ranks_for_level.get(key)
                if current is None or place < current[1]:
                    ranks_for_level[key] = (name, place)

            for key, (name, place) in ranks_for_level.items():
                profile = stats.get(key)
                if profile is None:
                    profile = stats[key] = {
                        "key": key,
                        "names": Counter(),
                        "zeroes": 0,
                        "boards": 0,
                        "points": 0,
                        "placeTotal": 0,
                        "eliteLevels": 0,
                        "loneWolfs": 0,
                        "placeCounts": [0] * 10,
                        "eliteEntries": [],
                        "loneWolfLevels": [],
                        "placements": [[] for _ in range(10)],
                    }
                profile["names"][name] += 1
                profile["boards"] += 1
                profile["points"] += 10 - place
                profile["placeTotal"] += place
                profile["placeCounts"][place] += 1
                frames = numeric_frame(row[2 + place * 2])
                behind_zero = frames - zero_frames if frames is not None and zero_frames is not None else None
                frames_gap = zeroes_gap if place == 0 else behind_zero
                profile["placements"][place].append((level_id, frames_gap))
                if place == 0:
                    profile["zeroes"] += 1
                    if second_place_is_blank:
                        profile["loneWolfs"] += 1
                        profile["loneWolfLevels"].append(level_id)
                if score9_is_blank:
                    profile["eliteLevels"] += 1
                    profile["eliteEntries"].append({
                        "levelId": level_id,
                        "place": place,
                        "framesBehindZero": behind_zero,
                    })

    finally:
        workbook.close()

    players = []
    level_details = {}
    placement_shards = [{} for _ in range(PLACEMENT_SHARD_COUNT)]
    for profile in stats.values():
        variants = profile.pop("names")
        profile["name"] = sorted(variants.items(), key=lambda item: (-item[1], item[0].casefold(), item[0]))[0][0]
        boards = profile["boards"]
        profile["averagePlace"] = profile.pop("placeTotal") / boards if boards else None
        profile["eliteEntries"].sort(key=lambda entry: entry["levelId"])
        profile["loneWolfLevels"].sort()
        placements = profile.pop("placements")
        for entries in placements:
            entries.sort(key=lambda entry: entry[0])
        placement_shards[placement_shard(profile["key"])][profile["key"]] = placements
        if profile["eliteEntries"] or profile["loneWolfLevels"]:
            level_details[profile["key"]] = {
                "elite": [[entry["levelId"], entry["place"], entry["framesBehindZero"]] for entry in profile.pop("eliteEntries")],
                "wolves": profile.pop("loneWolfLevels"),
            }
        else:
            profile.pop("eliteEntries")
            profile.pop("loneWolfLevels")
        players.append(profile)

    players.sort(key=lambda player: (player["key"], player["name"].casefold()))
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_PATH.open("w", encoding="utf-8", newline="\n") as output_file:
        json.dump({"levels": len(seen_levels), "players": players}, output_file, ensure_ascii=False, separators=(",", ":"))
        output_file.write("\n")
    with DETAILS_OUTPUT_PATH.open("w", encoding="utf-8", newline="\n") as output_file:
        json.dump({"players": level_details}, output_file, ensure_ascii=False, separators=(",", ":"))
        output_file.write("\n")
    PLACEMENT_OUTPUT_DIR.mkdir(exist_ok=True)
    for filename, shard in zip(PLACEMENT_OUTPUT_PATHS, placement_shards):
        with filename.open("w", encoding="utf-8", newline="\n") as output_file:
            json.dump({"players": shard}, output_file, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            output_file.write("\n")
    last_updated = update_last_updated(METADATA_OUTPUT_PATH)

    return len(seen_levels), len(players), duplicate_levels, len(level_details), last_updated


def publish_user_data() -> bool:
    """Commit only the generated site data and push it for GitHub Pages."""
    files = [
        path.resolve().relative_to(ROOT).as_posix()
        for path in (OUTPUT_PATH, DETAILS_OUTPUT_PATH, METADATA_OUTPUT_PATH, *PLACEMENT_OUTPUT_PATHS)
    ]
    try:
        subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(["git", "add", "--", *files], cwd=ROOT, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Could not stage website data for publishing: {exc}")
        return False

    changed = subprocess.run(["git", "diff", "--cached", "--quiet", "--", *files], cwd=ROOT, check=False)
    if changed.returncode == 1:
        commit = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", "--only", "-m", "Refresh User Level leaderboard data", "--", *files],
            cwd=ROOT,
            check=False,
        )
        if commit.returncode != 0:
            print("Could not create a Git commit for the updated user-level website data.")
            return False
    elif changed.returncode != 0:
        print("Could not check whether the user-level website data changed.")
        return False
    else:
        print("User-level summary files did not change; checking for pending commits to publish.")

    push = subprocess.run(["git", "push"], cwd=ROOT, check=False)
    if push.returncode != 0:
        print("User-level data is updated locally, but GitHub did not accept the push.")
        return False
    print("GitHub Pages update requested. The site will refresh after the deployment workflow finishes.")
    return True


if __name__ == "__main__":
    level_count, player_count, duplicate_count, detail_count, last_updated = export()
    print(f"Saved {OUTPUT_PATH}, {DETAILS_OUTPUT_PATH}, and placement files in {PLACEMENT_OUTPUT_DIR}")
    print(f"User levels: {level_count:,}; players: {player_count:,}; duplicate level rows skipped: {duplicate_count:,}")
    print(f"Last updated: {last_updated}")
    print(f"Summary size: {OUTPUT_PATH.stat().st_size:,} bytes")
    print(f"Players with level details: {detail_count:,}; level details size: {DETAILS_OUTPUT_PATH.stat().st_size:,} bytes")
    raise SystemExit(0 if publish_user_data() else 1)
