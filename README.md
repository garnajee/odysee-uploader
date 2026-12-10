# odysee-uploader

Prepare and publish videos to Odysee with two separate programs.

| Program | Responsibility |
|---|---|
| `odysee_prepare_upload.py` | Reads `config.toml`, identifies the profile, builds the metadata, prepares an MP4 with supported codecs, and writes `*.upload.json`. **Does not connect to Odysee.** |
| `odysee_upload.py` | Signs in to the account, selects the channel, uploads the MP4 over TUS, publishes the claim through `stream_create`, and returns its `claim_id`. **Does not process any media.** |

The historical OdyseeSync mode (ZIP package + Receptacle) remains available
with `--odysync`.

Repository: <https://github.com/garnajee/odysee-uploader>

---

## Table of contents

1. [Architecture](#1-architecture)
2. [Requirements and installation](#2-requirements-and-installation)
3. [Configuration](#3-configuration)
4. [Step 1 — prepare the video](#4-step-1--prepare-the-video)
5. [Step 2 — upload and publish](#5-step-2--upload-and-publish)
6. [Complete example](#6-complete-example)
7. [OdyseeSync mode](#7-odysseesync-mode)
8. [Tests](#8-tests)
9. [Security](#9-security)
10. [Troubleshooting](#10-troubleshooting)
11. [Known limitations](#11-known-limitations)
12. [License](#12-license)

---

## 1. Architecture

The code is split into modules with a single responsibility:

```text
odysee-uploader/
├── odysee_prepare_upload.py      # thin entry point
├── odysee_upload.py              # thin entry point
├── odysee_uploader/
│   ├── cli_prepare.py            # preparation arguments + output
│   ├── cli_upload.py             # upload arguments + output
│   ├── config.py                 # TOML discovery/merge, .env, profiles
│   ├── credentials.py            # credential priority
│   ├── metadata.py               # titles, descriptions, licenses, claims
│   ├── media.py                  # ffprobe, ffmpeg remux/transcoding
│   ├── preparation.py            # preparation orchestration + JSON
│   ├── http.py                   # standard library HTTP client
│   ├── tus.py                    # TUS (create/head/patch) + resume
│   ├── auth.py                   # /user/new, /user/signin, /user/me
│   ├── channels.py               # channel_list and channel selection
│   ├── thumbnail_upload.py       # upload to thumbs.odycdn.com
│   ├── publishing.py             # asynqueries + stream_create + polling
│   ├── publish_state.py           # restart-safe query/result evidence
│   ├── odysync.py                # historical OdyseeSync transport
│   ├── progress.py               # progress display
│   ├── errors.py                 # error hierarchy
│   ├── constants.py              # endpoints and constants
│   └── util.py                   # SHA-256, formatting, atomic writes
├── tests/                        # offline tests (unittest)
├── config.example.toml
├── .env.example
├── pyproject.toml
├── LICENSE
└── README.md
```

Each service receives its dependencies (HTTP client, API, cache) through its
constructor. The entry points only parse arguments and display results; they
immediately delegate to the package.

---

## 2. Requirements and installation

- Python **3.11+** (for `tomllib`);
- `ffmpeg` and `ffprobe` in `PATH` for preparation;
- no external Python dependency.

macOS:

```bash
brew install ffmpeg
```

Verification:

```bash
python3 --version
ffmpeg -version | head -1
ffprobe -version | head -1
```

Clone the repository:

```bash
git clone https://github.com/garnajee/odysee-uploader.git
cd odysee-uploader
```

The scripts run directly from the repository:

```bash
python3 odysee_prepare_upload.py --help
python3 odysee_upload.py --help
```

Optional installation as a package (adds the `odysee-prepare` and
`odysee-upload` commands):

```bash
python3 -m pip install -e .
odysee-prepare --help
odysee-upload --help
```

---

## 3. Configuration

### 3.1 Credentials

Three sources are accepted, in priority order:

1. environment variables:

   ```bash
   export ODYSEE_EMAIL='my-account@example.com'
   export ODYSEE_PASSWORD='my-password'
   ```

2. `.env` file:

   ```dotenv
   ODYSEE_EMAIL=my-account@example.com
   ODYSEE_PASSWORD=my-password
   ```

3. `[user]` section of `config.toml`:

   ```toml
   [user]
   email = "my-account@example.com"
   password = "my-password"
   ```

A variable already present in the environment is never overwritten by `.env`.
The `LBRY_EMAIL`, `LBRY_PASSWORD`, and `LBRY_AUTH_TOKEN` aliases are also
accepted. `ODYSEE_AUTH_TOKEN` / `--auth-token` can reuse a session without a
password.

### 3.2 Discovering `config.toml`

Without `--config`, files are searched in this order:

1. `config.toml` then `config.toml.local` in the current directory;
2. otherwise, the same files at the repository root.

`config.toml.local` is merged over `config.toml`: it can hold real credentials
and local overrides while `config.toml` remains versionable. `ODYSEE_CONFIG` or
`--config PATH` forces a single file.

The `.env` file is searched in the current directory, the repository root, and
the `config.toml` directory; `--env-file PATH` forces a specific file.

**Never commit `.env` or `config.toml.local` if they contain credentials.**
They are already listed in `.gitignore`.

### 3.3 `config.toml` structure

```toml
[user]
email = "my-account@example.com"
password = "my-password"

[files]
video_format = ".mp4"
excluded = []
thumbnail_path = "./data/"

[upload]
channel = "My main channel"
channel_url = "@my-main-channel"
channel_url2 = "@my-secondary-channel"
deposit = 0.01
price = false
language = "fr"
license_type = "creativeCommons"
license_notice = "Attribution 4.0 International"

[common]
telegram_url = "https://t.me/example"
download_url = "https://example.com/downloads"
odysee_url = "https://odysee.com/@my-main-channel:5"
odysee_url2 = "https://odysee.com/@my-secondary-channel:6"

# {content} is replaced by the profile description.
description_template = """
{content}

Useful links:

- community group (telegram): {telegram_url}
- main channel: {odysee_url}
- secondary channel: {odysee_url2}
- downloads: {download_url}
"""

[profiles.tutorials]
identifier = "tutorials-"
pretty_name = "Tutorials"
thumbnail_path = "tutorials.jpg"
tags = ["tutorial", "learning", "guide"]
description = """
Practical tutorials and step-by-step guides.
"""

[profiles.series]
identifier = "my.series."
pretty_name = "My series |"
thumbnail_path = "my.series.jpg"
tags = ["series", "episode", "learning"]
channel = "My secondary channel"
description = """
Episodes from an educational video series.
"""
```

Useful profile keys:

| Key | Role |
|---|---|
| `identifier` | file-name prefix that triggers the profile |
| `pretty_name` | base of the Odysee title |
| `description` | content inserted into `{content}` |
| `tags` | list of tags |
| `channel` | target channel; otherwise `[upload].channel` |
| `title_channel` | title suffix distinct from the target channel (optional) |
| `thumbnail_path` | thumbnail, resolved through `[files].thumbnail_path` |

A complete example is provided in `config.example.toml`.

---

## 4. Step 1 — prepare the video

```bash
python3 odysee_prepare_upload.py "/path/to/tutorials-12-03-2026.mkv"
```

The program:

1. discovers `config.toml` / `config.toml.local`;
2. selects the profile whose `identifier` prefixes the file name;
3. computes the title, claim name, description, tags, channel, language,
   license, and deposit;
4. resolves the local thumbnail;
5. prepares an **MP4 H.264 or H.265/HEVC + AAC**, preserving compatible
   streams with `-c copy` and `+faststart` when remuxing;
6. writes `tutorials-12-03-2026.upload.json` next to the MP4.

### 4.1 Profile selection

The profile whose `identifier` is a prefix of the file name is selected; when
several match, the longest prefix wins. `--profile NAME` forces a profile,
`--require-profile` rejects a video without a matching profile, and without a
match the program performs a generic preparation with a warning.

### 4.2 Title

The logic from the old `odysee-uploader` is preserved:

| File name | Produced title |
|---|---|
| `tutorials-12-03-2026.mkv` | `Tutorials 12 03 2026 \| My main channel` |
| `my.series.An.example.S02E03.06.05.2026.mkv` | `My series \| An Example S02E03 \| 06/05/2026 \| My secondary channel` |
| `my.series.S02E03.06.05.2026.mkv` | `My series \| S02E03 \| 06/05/2026 \| My secondary channel` |
| any other name | cleaned-up name + channel suffix |

The suffix is `title_channel`, otherwise the profile `channel`, otherwise
`[upload].channel`. `--title` forces the complete title.

### 4.3 Description

The profile description replaces `{content}` in
`[common].description_template`. Other `{name}` variables are replaced by
`[common]` keys. A missing variable is reported and left unchanged.
`--description` forces the final description.

### 4.4 MP4 conversion

The program probes the streams with `ffprobe`:

- **already compatible** (MP4 + H.264 or H.265/HEVC + AAC, 4:2:0 video) with the same source
  and output: no processing; with `--output`, a simple remux to the requested
  file;
- **compatible streams in another container** (for example MKV H.264/AAC or HEVC/AAC):
  **remux** without re-encoding, using `-c copy`:

  ```text
  ffmpeg -y -hide_banner -loglevel warning -nostdin \
      -i source.mkv -map 0:0 -map 0:1 -c copy \
      -sn -dn -movflags +faststart output.mp4
  ```

- **incompatible codecs or pix_fmt** (MPEG-4, MP3, H.264 10-bit, 4:2:2/4:4:4…):
  **transcoding** with `libx264` (`crf 20`, `preset medium`, `yuv420p`) + AAC
  160 kb/s stereo, with even dimensions.

H.264 accepts `yuv420p` and `yuvj420p`; HEVC also accepts `yuv420p10le`
(10-bit), without transcoding. HEVC playback depends on the viewer's browser
and device. Videos without audio are also accepted.

An existing compatible MP4 is reused unless `--force` is set. The file is
written to a `.part.mp4` and then renamed, so a truncated MP4 is never left
behind. `--no-transcode` allows remuxing only and fails when re-encoding would
be required.

> Preparation can take a while on a large video: transcoding happens once,
> before the upload.

### 4.5 Main options

| Option | Role |
|---|---|
| `--config TOML` | explicit configuration file |
| `--profile NAME` | forces a profile |
| `--require-profile` | fails when no profile matches |
| `--title`, `--name`, `--description` | force metadata values |
| `--tag TAG` | additional tag, repeatable or comma-separated |
| `--channel`, `--thumbnail`, `--language`, `--license`, `--bid` | force values |
| `--output MP4` | path of the prepared MP4 |
| `--metadata-out JSON` | path of the JSON file |
| `--no-write` | do not write the JSON file |
| `--dry-run` | compute everything without converting or writing |
| `--no-transcode` | refuse re-encoding |
| `--force` | run the conversion again |
| `--json` | JSON output on stdout |
| `--ffmpeg`, `--ffprobe` | explicit tool paths |

Examples:

```bash
# Simulation, no file written
python3 odysee_prepare_upload.py video.mkv --dry-run

# Force the profile and run the conversion again
python3 odysee_prepare_upload.py video.mkv --profile tutorials --force

# JSON output for another tool
python3 odysee_prepare_upload.py video.mkv --json > metadata.json
```

### 4.6 JSON metadata

The `*.upload.json` file notably contains:

```json
{
  "schema": 1,
  "source": "/path/video.mkv",
  "video": "/path/video.mp4",
  "profile": "tutorials",
  "title": "Tutorials 12 03 2026 | My main channel",
  "name": "tutorials-12-03-2026",
  "description": "…",
  "tags": ["tutorial", "learning", "guide"],
  "channel": "My main channel",
  "language": "fr",
  "languages": ["fr"],
  "license": "Creative Commons Attribution 4.0 International",
  "bid": "0.01000000",
  "thumbnail_path": "/path/data/tutorials.jpg",
  "thumbnail_url": "",
  "video_action": "remux",
  "video_codec": "h264",
  "audio_codec": "aac",
  "pix_fmt": "yuv420p"
}
```

Relative paths in the JSON are resolved against the JSON file during the
upload.

---

## 5. Step 2 — upload and publish

With the generated JSON:

```bash
python3 odysee_upload.py "/path/video.mp4" \
    --metadata "/path/video.upload.json"
```

Or without JSON, passing the metadata manually:

```bash
python3 odysee_upload.py video.mp4 \
    --title "My video" \
    --description "Description…" \
    --tag demo,demo2 \
    --channel "@my-channel"
```

The program rejects any file that is not `.mp4` and points to
`odysee_prepare_upload.py`.

Historical archives can pass `--legacy-claim-name`: the claim name then comes
from the MP4 file name verbatim, preserving uppercase letters, dots, and names
longer than 40 characters, as the previous Playwright-based workflow did.

### 5.1 Flow

1. load `.env` and `config.toml`;
2. sign in: `/user/new`, `/user/signin`, `/user/me`, verify the email;
3. list channels through `channel_list`;
4. select the channel (main by default, or `--channel`,
   `--channel-index`, `--channel-id`);
5. upload the local thumbnail to `https://thumbs.odycdn.com/upload` when
   needed;
6. obtain an upload token, create the TUS upload, send it in 50 MiB chunks;
7. call `stream_create` through the asynqueries API;
8. wait for the result and display the `claim_id`, the LBRY URL, and the web
   URL.

Publication is real: the claim is created on the selected channel.

### 5.2 Metadata priority

For each field, the order is:

1. command-line option;
2. `--metadata` JSON;
3. `config.toml` (`[upload]`);
4. default value.

Credentials follow the priority described in 3.1. The target channel follows:
`--channel` > JSON `channel` > `[upload].channel` > main channel.

### 5.3 Main and secondary channels

Odysee does not provide a "main channel" field. The program considers the
**oldest** channel to be the main one. To force a channel:

```bash
python3 odysee_upload.py --list-channels
python3 odysee_upload.py video.mp4 --metadata video.upload.json \
    --channel "@my-main-channel"
```

Other selectors: `--channel-index 2`, `--channel-id CLAIM_ID`,
`--odysee-channel-id CLAIM_ID`.

### 5.4 Thumbnails

Two options:

- `--thumbnail-file image.jpg` or `thumbnail_path` in the JSON: the file is
  uploaded to `thumbs.odycdn.com` (limit **5 MiB**) and the public URL is
  used;
- `--thumbnail-url https://…`: an already hosted URL.

### 5.5 Main options

| Option | Role |
|---|---|
| `--metadata JSON` | preparation metadata |
| `--config TOML`, `--env-file FILE` | explicit configuration |
| `--title`, `--name`, `--description` | override the JSON |
| `--legacy-claim-name` | preserve the file-name claim name (case, dots, full length) |
| `--tag`, `--language`, `--bid`, `--license` | override the JSON |
| `--channel`, `--channel-index`, `--channel-id` | channel selection |
| `--thumbnail-file`, `--thumbnail-url` | thumbnail |
| `--list-channels` | list channels and exit |
| `--dry-run` | login + selection + validation, without uploading |
| `--json` | JSON result on stdout |
| `--token-file`, `--no-token-cache` | session cache |
| `--skip-email-check` | diagnostics only |
| `--state-file FILE` | persist TUS URL, `query_id`, and final result without credentials |
| `--resume-query-id ID` | poll an existing publication without uploading again |
| `--force-new-upload` | explicitly ignore previous state and create another upload |

### 5.6 Output

```text
Publication complete.
  Claim ID   : <claim_id>
  LBRY URL   : lbry://@channel#<channel_id>/<name>#<claim_id>
  Web URL    : https://odysee.com/@channel:<channel_id>/<name>:<claim_id>
  query_id   : <query_id>
  TUS upload : https://.../v1/uploads/<upload_id>
```

`--json` produces a clean object on stdout (progress goes to stderr)
containing in particular `video`, `claim_id`, `permanent_url`, `web_url`,
`query_id`, `upload_url`, `channel`, `claim_name`, `title`, `description`,
`tags`, `license`, `bid`, and `thumbnail_url`.

The session cache is stored in
`~/.config/odysee-tus-upload/auth.json` (mode `0600`) and **never** contains
the password.

---

## 6. Complete example

```bash
# 1. Prepare: detected profile, title/description/tags/thumbnail, MP4
python3 odysee_prepare_upload.py "/data/tutorials-12-03-2026.mkv"

# 2. Check the result without publishing
python3 odysee_upload.py \
    "/data/tutorials-12-03-2026.mp4" \
    --metadata "/data/tutorials-12-03-2026.upload.json" \
    --dry-run

# 3. Publish
python3 odysee_upload.py \
    "/data/tutorials-12-03-2026.mp4" \
    --metadata "/data/tutorials-12-03-2026.upload.json" \
    --state-file "/data/tutorials-12-03-2026.publish-state.json"
```

If the process stops after `Publish started: query_id=...`, run the same
command again. The saved query is polled and the MP4 is not uploaded again.
For an older execution without a state file, resume explicitly:

```bash
python3 odysee_upload.py \
    "/data/tutorials-12-03-2026.mp4" \
    --metadata "/data/tutorials-12-03-2026.upload.json" \
    --state-file "/data/tutorials-12-03-2026.publish-state.json" \
    --resume-query-id QUERY_ID
```

Only use `--force-new-upload` after checking that the previous query or claim
failed definitively; otherwise Odysee may receive a duplicate claim.

With the package installed:

```bash
odysee-prepare video.mkv
odysee-upload video.mp4 --metadata video.upload.json
```

---

## 7. OdyseeSync mode

The historical mode remains available and does not publish a claim:

```bash
python3 odysee_upload.py --odysync \
    --video video.mp4 \
    --video-id dQw4w9WgXcQ \
    --channel "My channel" \
    --wait 600 \
    --wait-published 1800
```

It builds a ZIP with a manifest, sends it to the TUS Receptacle, verifies the
checksums, and tracks the Receptacle/IAPI statuses. The returned `remote_id`
is the TUS upload identifier, **not** a `claim_id`: publication is performed
by the OdySync/Receptacle backend.

Other useful commands:

```bash
# Check the TUS server capabilities
python3 odysee_upload.py --check-server

# Build and validate the ZIP without uploading
python3 odysee_upload.py --package-only --video video.mp4 --video-id ID

# List the IAPI channels
python3 odysee_upload.py --odysync --list-channels
```

`--zip` is reserved for this mode; publish mode sends a raw MP4.

---

## 8. Tests

The tests are offline and require neither an Odysee account nor ffmpeg:

```bash
python3 -m unittest discover -s tests -v
```

They cover configuration merging, profiles, titles, licenses, claim names,
stream compatibility, TUS encoding, OdyseeSync manifests, and publish result
extraction.

---

## 9. Security

- `.env`, `config.toml`, and `config.toml.local` are ignored by Git.
- The session cache never contains the password and is created with `0600`.
- Credentials are read from the environment first.
- Metadata and state files are written atomically.
- Only publish content you have the rights to and comply with Odysee's terms
  of service.

---

## 10. Troubleshooting

| Symptom | Cause / solution |
|---|---|
| `missing Odysee credentials` | set `ODYSEE_EMAIL`/`ODYSEE_PASSWORD`, `.env`, or `[user]` |
| `email not verified` | verify the Odysee account email |
| `the video must be in .mp4 format` | run `odysee_prepare_upload.py` first |
| `ffmpeg not found` | install ffmpeg and check `PATH` |
| `no profile for …` | fix `identifier`, use `--profile` or `--require-profile` |
| thumbnail not found | check `[files].thumbnail_path` and the profile file name |
| `invalid claim name` | by default 1 to 40 characters `a-z`, `0-9`, `-`; use `--legacy-claim-name` for historical file-name names |
| `HTTP 401/403` | expired session: delete the cache or use `--no-token-cache` |
| very long `pending` publication | keep the same `--state-file`; polling tolerates network timeouts and can be restarted |
| `TUS PATCH interrupted` | the client queries the server offset and resumes the missing bytes automatically |
| initial `TUS upload not found` | newly-created uploads are retried for 30 seconds before failing |
| stopped after `Publish started` | rerun with the same state file, or use `--resume-query-id ID` |

---

## 11. Known limitations

- Publish mode relies on internal web endpoints (`asynqueries`,
  `uploads-v4`) that may change without notice.
- The "main" channel is a heuristic (the oldest one): check with
  `--list-channels` or force the channel.
- Authentication, the TUS upload, and thumbnail upload were validated with a
  real account; after publishing, check the returned `claim_id` and web URL,
  then confirm that the claim actually appears in the Odysee index.
- TUS PATCH interruptions resume within the running process. After a full
  process restart, a publication with a persisted `query_id` resumes polling;
  an upload that never reached `stream_create` must be created again because
  bearer upload tokens are deliberately not written to disk.
- Preparation publishes nothing and does not verify content rights.
- `price = true` is not supported: the claim is published without a paywall.
- Some titles or descriptions depend on the file name and profile: use
  `--dry-run --json` to check before uploading.
- Comply with Odysee's terms of service and content rights.

---

## 12. License

MIT. See [LICENSE](LICENSE).
