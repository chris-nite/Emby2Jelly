# emby2jelly

Migrate **watched status, playback progress, play counts, last-played dates and favorites** from an **Emby** server to a **Jellyfin** server, per user, using only the public HTTP APIs.

Jellyfin cannot import an Emby database (4.x), so after switching servers every user starts with an empty watch history. This script copies that history over so nobody has to re-mark hundreds of titles.

> Unofficial community tool, not affiliated with Emby or Jellyfin. Always run with `--dry-run` first and back up your Jellyfin config before a real run.

---

## Features

- Transfers per user, for **movies and episodes**:
  - played / unplayed state
  - resume position (partially watched items)
  - play count and last-played date
  - favorite flag
- **Robust matching** between both libraries (see [How matching works](#how-matching-works)).
- **Dry-run mode** that shows what would happen without writing anything.
- **Creates missing Jellyfin users** on request (`--create-users`).
- **User name mapping** when names differ between servers (`--user-map`).
- **Two-step mode**: export from Emby to a JSON file, import into Jellyfin later (`--export` / `--import`).
- Fast: items are fetched in pages of 500, not one request per title.
- Clear error messages (HTTP status plus hint, API keys are never printed).
- Automatic retries on network errors and 5xx responses.
- Writes a human-readable report (`RESULTS.txt`) including every title that could not be matched.
- Automatic fallback to the legacy Jellyfin user-data endpoint on older servers.
- Safe to re-run: values are set, not added up.

## Requirements

- Python 3.8 or newer
- [`requests`](https://pypi.org/project/requests/)
- A running Emby server and a running Jellyfin server, both reachable from the machine running the script (they can run side by side on different ports)
- An API key for each server
- The same media already scanned in Jellyfin, with metadata identified (see [Tips](#tips-for-best-results))

```bash
pip install requests
```

## Quick start

1. **Create API keys**
   - Emby: *Dashboard → Advanced → API Keys*
   - Jellyfin: *Dashboard → Advanced → API Keys*

2. **Create `settings.ini`** next to the script (it is generated automatically on first start if missing):

   ```ini
   [Emby]
   EMBY_URLBASE = http://192.168.1.10:8096
   EMBY_APIKEY = your_emby_api_key

   [Jelly]
   JELLY_URLBASE = http://192.168.1.10:8097
   JELLY_APIKEY = your_jellyfin_api_key
   ```

   Do not add a sub-path such as `/jellyfin/` unless you really use a reverse proxy with that path.

3. **Dry run** (nothing is written to Jellyfin):

   ```bash
   python emby2jelly.py --dry-run
   ```

4. **Real run**:

   ```bash
   python emby2jelly.py
   ```

5. Check `RESULTS.txt` for titles that were not found, then spot-check a few users in Jellyfin.

## Command-line options

| Option | Description |
|---|---|
| `--config PATH` | Path to the config file (default: `settings.ini`) |
| `--users "A,B"` | Only migrate these Emby users (comma-separated, case-insensitive) |
| `--user-map EMBY=JELLYFIN` | Map an Emby user name to a different Jellyfin name. Repeatable |
| `--create-users` | Create Jellyfin users that do not exist yet |
| `--new-user-pw PASSWORD` | Password for newly created users (otherwise you are prompted per user) |
| `--dry-run` | Read and match only, write nothing to Jellyfin |
| `--export FILE` | Read from Emby and save to a JSON file, then exit |
| `--import FILE` | Read from a JSON file instead of Emby |

`--export` and `--import` cannot be combined.

### Examples

```bash
# Only two users, one of them has a different name in Jellyfin
python emby2jelly.py --users "Max,Anna" --user-map "Max=max.m"

# Create missing users, ask for each password
python emby2jelly.py --create-users

# Create missing users with a shared initial password
python emby2jelly.py --create-users --new-user-pw "ChangeMe123"

# Export now, import later (e.g. after Emby has been shut down)
python emby2jelly.py --export emby.json
python emby2jelly.py --import emby.json --dry-run
python emby2jelly.py --import emby.json
```

## How matching works

For every item played, partially played or favorited in Emby, the script looks for the corresponding item in the Jellyfin library of the target user. Strategies are tried in this order and the first hit wins:

| Item type | Order of strategies |
|---|---|
| Movie | 1. IMDb / TMDb / TVDb ID, 2. exact normalized title **and** production year |
| Episode | 1. episode IMDb / TMDb / TVDb ID, 2. series ID + season + episode number, 3. series name + season + episode number |

Notes:

- Episodes are **never** matched by title alone, which avoids marking "Pilot" of the wrong series as watched.
- Movies without a production year are not matched by title, to avoid false positives.
- If several Jellyfin items share the same ID (for example multiple versions), all of them are updated.
- The report shows which method produced how many matches.

## What gets written to Jellyfin

For each matched item the script sets:

| Field | Value |
|---|---|
| `Played` | as in Emby |
| `PlayCount` | Emby value (at least 1 for played items) |
| `PlaybackPositionTicks` | Emby resume position, `0` for fully played items |
| `LastPlayedDate` | Emby value, if present |
| `IsFavorite` | as in Emby |

Series-, season-, collection- and playlist-level data, user settings, permissions, ratings and library structure are **not** migrated.

## Output

- Console: progress per user, counts of transferred, unmatched and failed items, matches per method.
- `RESULTS.txt`: per-user summary with the full list of unmatched titles and write errors.
- `--export` file: JSON of the form `{"version": 1, "users": {"UserName": [record, ...]}}`. Each record holds type, name, year, provider IDs, series info, season/episode numbers and the user data listed above.

## Function reference

### Infrastructure

| Function / class | Purpose |
|---|---|
| `ApiError` | Exception carrying the HTTP status and a short message |
| `Server` | Thin HTTP client around `requests.Session` with timeouts and up to 3 attempts on connection errors and 5xx responses. Authentication is sent via headers only |
| `Server.call()` | Executes a request, returns parsed JSON (or `None`), raises `ApiError` on unexpected status codes |
| `explain()` | Turns an `ApiError` into a readable hint (401/403 key problem, 404 wrong URL or path, connection problem) without revealing keys |
| `die()` | Prints an error and exits with a non-zero code |
| `norm_url()` | Adds `http://` if missing and strips the trailing slash |
| `norm_name()` | Case-folds and strips punctuation for title comparison |
| `provider_ids()` | Extracts IMDb / TMDb / TVDb IDs from an item |
| `label_of()` | Human-readable label for reports (`Series S01E02 - Title`, `Movie (Year)`) |

### Configuration

| Function | Purpose |
|---|---|
| `load_config()` | Reads `settings.ini`; creates a template if the file does not exist |
| `check_key()` | Stops with a clear message if an API key is empty or still a placeholder |
| `parse_args()` | Defines and validates the command-line options |

### Emby side (source)

| Function | Purpose |
|---|---|
| `fetch_items()` | Paged retrieval of `/Users/{id}/Items` (500 per page), shared by both servers |
| `series_map()` | Maps series IDs to their provider IDs |
| `to_record()` | Converts an item plus its `UserData` into a neutral record |
| `collect_emby_user()` | Queries played, resumable and favorite items for one user and merges them |
| `collect_emby()` | Lists Emby users, filters by `--users`, collects every user's records |

### Jellyfin side (target)

| Function / class | Purpose |
|---|---|
| `Index` | In-memory lookup tables of the Jellyfin library (by ID, episode, series name, title and year) |
| `Index.add()` | Adds one Jellyfin item to the lookup tables |
| `Index.find()` | Finds the matching Jellyfin item(s) for an Emby record and reports the method used |
| `build_index()` | Builds the index from the target user's library |
| `Writer` | Writes user data to Jellyfin |
| `Writer.write()` | Calls `POST /UserItems/{id}/UserData` and falls back to `POST /Users/{userId}/Items/{id}/UserData` on older servers |
| `migrate()` | Main workflow: map/create users, build index, match, write (or only count in dry-run), generate `RESULTS.txt` |
| `main()` | Entry point: source (Emby or file), optional export, then migration |

## API endpoints used

Emby (read-only): `GET /Users`, `GET /Users/{id}/Items`

Jellyfin: `GET /Users`, `GET /Users/{id}/Items` (read), `POST /Users/New` (only with `--create-users`), `POST /UserItems/{id}/UserData` or `POST /Users/{userId}/Items/{id}/UserData` (write)

## Tips for best results

- Scan your libraries in Jellyfin **before** migrating and refresh missing metadata. Unidentified items cannot be matched by ID.
- Use the same media files and naming in both servers, or at least the same provider IDs.
- Run `--dry-run` first and compare the match counts against your expectations.
- Keep Emby running until you have verified the result in Jellyfin.
- Jellyfin user names are matched case-insensitively. Use `--user-map` if the names differ.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `Access denied (HTTP 401/403)` | Wrong or mixed-up API key |
| `Path not found (HTTP 404)` | Wrong URL, port or sub-path in `settings.ini` (for example `/jellyfin/` without a reverse proxy) |
| `Connection error` | Server not reachable, wrong IP or port, firewall |
| `Jellyfin user ... is missing` | Create the user manually, use `--create-users`, or use `--user-map` |
| Many unmatched titles | Missing or wrong metadata in Jellyfin, or different libraries on both servers |
| `ModuleNotFoundError: requests` | Run `pip install requests` (inside your virtual environment if you use one) |

## Limitations

- Movies and episodes only. Music, books, photos and live TV are not handled.
- Resume positions are copied as stored. If the file differs between servers (different cut or version), the position may not make sense.
- Last-played dates are taken from Emby. If Emby has none, Jellyfin keeps its own default.
- Matching quality depends on metadata. Titles without usable IDs are matched by name and year (movies) or series name, season and episode (episodes) only.
- Written for current Emby 4.x and Jellyfin 10.x APIs. Other versions may behave differently.

## Security

`settings.ini` contains API keys. Do not commit it:

```gitignore
settings.ini
RESULTS.txt
*.json
```

Revoke the API keys in both dashboards when you are done.

## Credits

Inspired by the original [Emby2Jelly](https://github.com/Marc-Vieg/Emby2Jelly) project by CobayeGunther / Marc-Vieg, which pioneered the API-based approach. This version is a complete rewrite with a different authentication method, additional data (progress, play count, dates, favorites), paged retrieval and stricter matching.

## License

Choose a license before publishing (for example MIT) and add it as `LICENSE`.
