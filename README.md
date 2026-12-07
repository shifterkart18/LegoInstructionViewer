# LEGO Instruction Viewer

Portable Windows desktop viewer for the organized LEGO instruction archive.
The executable owns a WebView2 window backed by a localhost-only FastAPI
service. Closing the application window stops the service, and using **Quit
viewer** closes both. Normal viewer use treats the archive as read-only.
Application data is stored only in `data`, `media`, `cache`, and `backups`.

Microsoft Edge WebView2 Runtime is required. Windows 11 and current Microsoft
Edge installations normally include it. If it is absent, the launcher shows
an installation link instead of falling back to an obsolete browser engine.

## Development

`run-dev.ps1` and `build.ps1` use `.venv` when it exists (tested with Python
3.15), and otherwise fall back to `python` on the PATH.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Set-Location frontend
npm install
npm run build
Set-Location ..
.\run-dev.ps1
```

The first launch indexes the archive in the background. Use **Full reindex**
after making large external changes to the collection.

## Official instruction discovery

Looking up official LEGO instruction PDFs for missing sets uses LEGO's public
product catalog, which needs the `x-api-key` value that LEGO's own building
instructions page sends. No key is stored in this repository. Set it as a
user environment variable to enable that source (other sources work without it):

```powershell
[Environment]::SetEnvironmentVariable("LEGO_CATALOG_API_KEY", "<key>", "User")
```

## Tests

```powershell
$env:PYTHONPATH = "backend"; .\.venv\Scripts\python -m pytest backend\tests
Set-Location frontend
$env:VIEWER_BASE_URL = "http://127.0.0.1:<port>"
npm run test:reader   # reader navigation, focus mode, booklets, bookmarks
npm run test:e2e      # full browser suite (slow)
```

The browser tests drive a running viewer and change its state (reading
positions, review decisions), so point them at a viewer started on a copy of
`data`, not your everyday one.

## Reader controls

Bookmarks and notes jump to their page when clicked. The reader remembers the
last booklet you read in each set and your position in every booklet. With the
pages focused:

| Key | Action |
| --- | --- |
| Right arrow, Page Down, N / Left arrow, Page Up, P | Next / previous page |
| Home / End | First / last page |
| + / - / Ctrl+scroll | Zoom in / out |
| 0 / W | Fit page / fit width |
| R | Rotate |
| ] / [ | Next / previous booklet |
| F / Esc | Enter / leave focus mode |

## Catalog completeness

When `_organization\reports\completeness_report.json` is present, the viewer
adds a **Missing** mode. It lists metadata-only catalog gaps by theme and
subtheme without creating empty archive folders, placeholder PDFs, favorites,
or history records for unavailable sets. Regenerate the report with:

Every retained catalog record remains visible. Conventional sets without local
instructions are labeled **Missing locally**. Nonstandard identifiers,
incomplete part records, and mixed-theme records are labeled **Catalog entry:
review needed** instead of being silently omitted. Product categories excluded
by policy, such as books and gear, remain outside the instruction catalog.

```powershell
python "D:\My Lego Instructions\_organization\completeness_audit.py"
```

## Rich catalog metadata

Use **Tools > Refresh metadata** to download the official Rebrickable bulk CSV
files without scraping web pages or issuing per-item API calls. Downloads are
sequential, conditionally requested, limited to one successful check per day,
validated as compressed CSV, checksummed, and atomically stored under
`data\catalog`.

After a successful refresh, the CSV files are streamed into the separate
`data\metadata.sqlite3` database. The importer builds a new validated database
and atomically promotes it, leaving favorites and other personal viewer state
in `data\viewer.sqlite3`.

The updater stops immediately on HTTP 403 or 429 instead of retrying
aggressively. Rebrickable attribution is stored with the downloaded catalog.

Rich metadata is shown on local and missing-set detail pages:

- Catalog year, part totals, unique part and color counts.
- Dominant color palette.
- Minifigure identities and quantities.
- Expandable complete parts inventory.
- Local booklet and instruction page statistics.

Metadata images are requested lazily from Rebrickable's CDN. The backend
resolves image URLs from opaque catalog identifiers, permits only the expected
HTTPS CDN host, validates size and image content, and stores successful
responses under `cache\metadata-images`.

Set cards prefer the content-addressed managed media catalog, then an indexed
legacy local image, and finally the Rebrickable catalog image. Managed WebP
blobs live under `media\blobs` and their set associations live in the separate
`data\media.sqlite3` database. Set profiles expose up to 15 local managed
images without duplicating identical content across set folders. Local managed
images and additional catalog images open in a full-size viewer with keyboard
navigation and an explicit close control.

Sets without a discoverable real image remain tracked and are visibly marked
**Image needed**. Expanding **Additional catalog images** performs bounded,
lazy discovery from Rebrickable and original Internet Archive images, caching
at most 15 validated files. BrickLink is not automated because its supported
image API requires authentication, and LEGO does not publish a stable
unauthenticated product-image API.

## Near-duplicate image review

Use **Tools > Review duplicate images** after generating
`_organization\reports\near_duplicate_review.jsonl`. The review workspace
shows candidate images side by side with their resolution, file size,
transparency, source, and set associations. The analyzer recommendation is
visibly marked, but the human reviewer selects which image should be kept.

Review decisions are stored separately in `data\viewer.sqlite3`. Selecting an
image does not modify or delete any media blob or set association. Groups may
also be marked **Not duplicates** or **Needs review**, and every decision can
be cleared. If a later analysis changes a group's membership, its previous
decision is marked stale and must be reviewed again.

Use **Tools > Scan PDF pages** to populate instruction page statistics for the
whole local archive. Opening a local set also scans any stale or previously
unseen booklets for that set. Use **Tools > Browse rankings** for largest,
oldest, newest, and most instruction-page views.

Booklets without a saved reading position open in **Fit page** view. Existing
booklet-specific reading positions and zoom choices remain unchanged.

## State protection

- Use **Export state** to download a portable JSON copy of favorites, history,
  reading positions, bookmarks, and notes.
- `POST /api/system/backup` creates a validated SQLite online backup.
- The application never writes into theme, subtheme, or set folders.

## Diagnostics

- Runtime logs are stored in `data\logs\viewer.log`.
- Logs rotate at 5 MB and retain five older files.
- Use **Download log** in the viewer header to save the current log.
- Logs include startup and shutdown, indexing, state backups and imports,
  rejected requests, browser-reported errors, and unhandled exceptions.
- Archive file contents and absolute archive paths are not logged.
