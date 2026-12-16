# microtube
A YouTube clone without the bloatware | student project

MicroTube is a Docker Compose project with a minimal video player, public
playback, authenticated uploads and a personalized home feed.

---

The project may be deployed here: https://krll-corp--microtube-frontend.us-east.modal.run

Deepwiki: https://deepwiki.com/krll-corp/microtube

![main page render](assets/main-page.png)

The renders are design targets for the pixel-style interface. The header offers
light, dark and system themes. [Home render](assets/main-page.png) ·
[Watch render](assets/video-page.png) · [Design rules](AGENTS.md#visual-design-system-all-frontends)

Earlier interface previews use demo content. [Light home](docs/screenshots/home.jpg) ·
[Dark home](docs/screenshots/home-dark.jpg) · [Watch](docs/screenshots/watch.jpg) ·
[Mobile watch](docs/screenshots/watch-mobile.jpg)

Watch pages with real uploaded metadata. [Desktop](docs/screenshots/watch-live.jpg) ·
[Mobile](docs/screenshots/watch-mobile-live.jpg)

## Launch

On the first run, copy `.env.example` to `.env` and set `POSTGRES_PASSWORD`.
Keep the existing `.env` and database password when upgrading.

Start the full cluster. The first launch downloads the embedding models.

```sh
docker compose up -d --build --wait --wait-timeout 3600
```

To start or rebuild one service, replace `frontend-upload` with its Compose name.
Compose also starts any declared dependencies.

```sh
docker compose up -d --build frontend-upload
```

These addresses use the defaults in `.env.example`.

| Service | Local address | Role |
| --- | --- | --- |
| `frontend-main` | [Home](http://127.0.0.1:8080/) | Feed, search and player |
| `frontend-monitor` | [Status](http://127.0.0.1:8081/) | HTTP availability |
| `frontend-upload` | [Upload](http://127.0.0.1:8082/) | Upload form and progress |
| `frontend-auth` | [Account](http://127.0.0.1:8083/) | Registration and sign-in |
| `backend-video` | [Docs](http://127.0.0.1:3030/docs) | Streaming, thumbnails and feed |
| `backend-text` | [Docs](http://127.0.0.1:3031/docs) | Semantic search |
| `backend-upload` | [Docs](http://127.0.0.1:3032/docs) | Upload API |
| `backend-auth` | [Docs](http://127.0.0.1:3033/docs) | Session API |
| `backend-ai-video` | [Docs](http://127.0.0.1:4001/docs) | Video embeddings |
| `backend-ai-text` | [Docs](http://127.0.0.1:4002/docs) | Text embeddings |
| `backend-indexing` | Internal worker | Indexing |
| `db-videos`, `db-users` | Internal port 5432 | PostgreSQL |

`BIND_ADDRESS` selects the host interface for published ports and defaults to
`127.0.0.1`. Navigation uses the default frontend ports. Use the same hostname
for Account, Upload and Home so the pages share a session cookie.

All frontends use the Tiny5 `m` as their tab icon at `/shared/icons/favicon.png`.
They also serve `/favicon.ico` and the Apple Home Screen icon at
`/apple-touch-icon.png`.

Report vulnerabilities using the contact at `/.well-known/security.txt` on the
main frontend in Compose and on Modal. Update `Expires` in the
[source file](frontend/main/app/.well-known/security.txt) when renewing the contact.

The main frontend serves the team credits at `/humans.txt` and links to the web
app manifest at `/manifest.webmanifest`, which starts at Home. `/robots.txt`
points to `/sitemap.xml`. The sitemap lists Home and public watch pages from the
video catalog and includes video metadata when the title and description are
available. Larger catalogs use a sitemap index. Home carries the Google Search
Console verification meta tag for the Modal address; keep it to retain access.

## Using MicroTube

Sign in through Account to see Upload in the header. Opening the upload page
without a valid session redirects to Account. Choose a video and give it a title.
Upload detects the container from the file. It accepts formats including MP4,
QuickTime (MOV), MKV, WebM and AVI. Compatible tracks are kept or repackaged into
MP4. FFmpeg converts other tracks to H.264/AAC on the CPU. The form shows a
separate progress bar for transcoding. A preview may be unavailable before
conversion if the browser cannot play the source format.
Description, whitespace-separated tags and a thumbnail are optional. The upload
API accepts JPEG, PNG and WebP thumbnails up to 16 megapixels. An empty
picker uses the first video frame. Video and thumbnail files have no fixed
byte limit. The browser sends adaptive parts of up to 64 MiB. For larger videos
it keeps two requests in flight and starts the next part as soon as one is
confirmed. The server records confirmed byte ranges and checks that they cover
the whole video before publishing. Click Upload video again in the same form to
resume interrupted parts. The server overlaps session and database setup with the
transfer. After confirming the parts of a large video, it checks the format and
publishes the video in the background. Allow disk space for the temporary
upload, the converted MP4 and the stored chunks. On a new upload, the service
clears that account's pending parts after 24 hours without updates. The form
clears after a successful upload.
Retrying the same submission returns its original video ID if already published.

Open the returned watch link to play the video or share its ID. Watch pages
load titles, descriptions and tags from PostgreSQL and use native video controls.
For signed-in viewers, the player saves the current position in seconds and
resumes there when the video is reopened. Finishing a video clears its saved
position. Views that met the recommendation threshold remain in watch history.
Positions are private to each account.
After upload, FFmpeg prepares two-second HLS segments in the background for
720p, 1080p and 4K tiers supported by the source resolution. New HLS playlists
address the segments by byte range inside one fMP4 file per quality. Once ready,
reload the watch page to use Auto or choose a quality. The original MP4 stays
available through HTTP Range while processing and for older videos. Range reads
check the manifest and the requested MP4 parts.
The hls.js player aims to buffer 60 seconds ahead, with a cap of 120 seconds.
The Related videos panel shows up to three matches by cosine distance once the
current video has been indexed. On narrow screens the cards appear below the player.
Cards on Home, in search results and in Related videos show the MP4 duration as
`M:SS` or `H:MM:SS`. Cards show `--:--` when the duration is unavailable.

Home loads 24 cards at a time as you scroll. Guests and accounts with too
little history get a shuffled catalog. For signed-in users, the player
records a view after 30 seconds of playback or half the clip, whichever is
shorter. The first personal feed uses 25 distinct watched videos with ready
embeddings and refreshes after five more eligible views.

Sign in and enter a phrase in the header search. The search service ranks the
indexed catalog by similarity between the query embedding and video or tag
embeddings and returns the top 20 video cards. Each result contains the video
ID, title, duration, optional thumbnail version and the author's handle and name
when available.

Search for `@handle` to find public channels by handle prefix, including as a
guest. Author links on video and search pages open channels by their handles.
Existing channel URLs with UUIDs remain valid. A signed-in
user's Account link opens their channel with controls for editing the profile,
editing video metadata and thumbnails, and deleting their videos. In Account
settings, expand **Change password** or **Change email**. Both require the current
password. To change the password, confirm the code sent to the account's
verified address. A confirmed change revokes every existing session.

Registration collects an email address and sends a six-digit code through
Gmail SMTP. Verify the email to create the account and sign in. The code expires
after ten minutes and permits five attempts. An email change uses the same
code flow and takes effect once the new address is confirmed. Existing users
can sign in and add an email with their current credentials.

On the sign-in page, choose **Forgot password?** and enter the verified email
on the account. Enter the six-digit code and the new password twice. The code
expires after ten minutes and permits five attempts. A successful reset signs
out existing sessions. Use the new password to sign in again.

Set `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD` and `AUTH_EMAIL_CODE_SECRET` in `.env` for
Compose or in the `microtube` secret for Modal. Use at least 32 random characters
for the code secret. MicroTube sends from the Gmail address using STARTTLS on
port 587. Use a [Google app password](https://support.google.com/accounts/answer/185833)
with 2-Step Verification enabled for the sender.

Sign-in and registration return HTTP 429 with `Retry-After` when a limit is
reached. The form shows a fixed waiting time for each action.
Set `AUTH_REGISTER_LIMIT`, `AUTH_LOGIN_LIMIT` and `AUTH_LOGIN_IP_LIMIT` in `.env`
for Compose or in the `microtube` secret for Modal. Modal shares attempt counts
across auth containers.

Sessions expire one hour after login or the latest renewal by default
(`AUTH_TOKEN_TTL_SECONDS`). Clicks, key presses and scrolling renew both the
session and its cookie, at most once every 15 seconds per page with the default
timeout. Restarting auth in Compose signs users out. Modal persists sessions in
a shared Dict across container restarts. Compose removes expired sessions in
the background. Modal Dict removes inactive entries after seven days.
The browser sends double SHA-256 digests. Auth stores password digests using
Argon2id with a fresh random salt per password. Existing accounts upgrade on
their next successful sign-in.
Keep an auth version that reads Argon2id when rolling back releases after an
upgrade. Browser hashing requires HTTPS outside localhost. Set
`AUTH_COOKIE_SECURE=true` when serving
the app over HTTPS. [Authentication details](AGENTS.md#authentication)

## Current limitations

- The monitor checks HTTP availability. Use Compose logs for indexing and
  database issues.

## API quick reference

The backend routes are listed below. The main frontend proxies video routes
through `/api/video/` and search through `/api/search`. API clients can send a
session cookie or a Bearer token for authenticated calls. Cookie-authenticated
writes require a matching Origin.

| Backend | Route | Result |
| --- | --- | --- |
| Video | `GET /feed?limit=24` | Personal or shuffled cards with a continuation cursor |
| Video | `GET /catalog?limit=24&after=<id>` | Public catalog ordered by ID |
| Video | `GET /thumbnail?id=<id>` | JPEG preview |
| Video | `GET /metadata?id=<id>` | Title, description, duration, tags, author handle and name, and available HLS variants |
| Video | `GET /related?id=<id>` | Up to three similar indexed video cards |
| Video | `GET /videos?id=<id>` | MP4 playback with Range support |
| Video | `POST /history?id=<id>` | Records an authenticated view |
| Video | `GET /progress?id=<id>`, `POST /progress?id=<id>` | Reads or saves the signed-in viewer's playback position. Send `position_seconds: null` to clear it. |
| Upload | `POST /part?kind=video&offset=0` | Appends an upload part and returns the confirmed offset |
| Upload | `GET /parts` and `POST /parts?offset=<offset>&size=<bytes>` | Reports the part limit and confirms independently saved video ranges |
| Upload | `POST /upload` | Publishes the video or returns `202` for background processing |
| Upload | `GET /status` | Checks processing with the same session and `Idempotency-Key` |
| Auth | `GET /auth/channels?q=@north` | Public channel matches with handle and name |
| Auth | `POST /auth/refresh` | Renews a valid session and updates its cookie |
| Auth | `POST /auth/register` | Sends an email code and returns a registration ID with `202` |
| Auth | `POST /auth/register/verify` | Creates the account and issues a session after confirmation |
| Auth | `POST /auth/password/change` | Checks the current password and sends a confirmation code |
| Auth | `POST /auth/password/change/verify` | Confirms and saves the new password for the signed-in account |
| Auth | `POST /auth/password/reset` | Takes an email and returns a verification ID with `202` |
| Auth | `POST /auth/password/reset/verify` | Checks the code, updates the password and revokes sessions |
| Auth | `POST /auth/email/change` | Checks the current password and sends a code to the new address |
| Auth | `POST /auth/email/change/verify` | Confirms and saves the address for the signed-in account |
| Text | `GET /search?req=fox&limit=20` | Ranked results for a signed-in user |

Upload responses with status `202` report processing state and optional
transcoding progress. For a multipart upload that needs transcoding and
omits `Idempotency-Key`, the initial response includes a generated key for
polling. The video description is available through `GET /metadata`.

## Data and upgrades

PostgreSQL stores metadata, embeddings, accounts and viewing history.
For existing Compose databases, apply the channel columns and indexes in place:

```sh
docker compose exec -T db-users sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d users' < db/users/init.sql
docker compose exec -T db-videos sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d videos' < db/videos/init.sql
```

Existing accounts receive a generated handle and can update it on their channel.
For video ID `Ab12_cdE`, the 64 MiB media parts live in `/videos/Ab/12_cdE/`
and the JPEG preview lives at `/videos/Ab/12_cdE.jpg`. Older uploads get a
preview on their first thumbnail request. The media, database and model
cache volumes survive container recreation. HLS assets are written to
`/videos/.hls/Ab/12_cdE/` and served by the main frontend. Generation uses
temporary space for a copy of the source and the encoded segments.

Fresh databases initialize their schemas automatically. For an existing
pgvector database, apply the feed and playback position schema with
`db-videos` running before rebuilding the video service.

```sh
docker compose exec -T db-videos sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/videos/recommendations.sql
```

Apply the users schema to an existing Compose volume before using email
verification or password recovery. The update runs in place.

```sh
docker compose exec -T db-users sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/users/init.sql
```

Volumes with the old JSONB vector schema need a pgvector migration before
using the current services. [Schema and storage details](AGENTS.md#storage-and-upload)

### PostgreSQL 18 on Modal

Production in Modal's `main` environment uses PostgreSQL 18 on
`microtube-postgres`. The `microtube-postgres-pg16` volume holds the PostgreSQL 16
backup from before cutover.

To deploy production from the repository root, select the migrated volume.

```sh
MODAL_ENVIRONMENT=main MICROTUBE_POSTGRES18_VOLUME=microtube-postgres python3.13 deploy.py
```

The `cd` workflow reads `MICROTUBE_POSTGRES18_VOLUME` from GitHub Actions
repository variables.

## Development

The `frontend-ai` workflow runs five browser scenarios in separate test stacks.
They cover registration through opening a newly uploaded video, guest and
signed-in search, player controls, mobile layout and theme persistence, and
keyboard navigation from search results to playing a related video. The review
includes screenshots of file rejection, upload in progress and keyboard focus.
The test cancels and retries a timed-out model request once.
The artifact retains the browser action trace if the model cannot finish its review.

Deploy the complete application to Modal with its Python SDK and an authenticated
Modal profile. GPU use requires a payment method on the Modal account. Start a
fresh environment with the command below. For production, select the migrated
volume as described under [PostgreSQL 18 on Modal](#postgresql-18-on-modal).

```sh
python3.13 deploy.py
```

GitHub Actions can authenticate using the `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`
repository secrets. Application credentials live in the named Modal secret.

Run the `cd` workflow manually from GitHub Actions after configuring these secrets.
Deployments run one at a time. The workflow uses Python 3.13 and Modal SDK 1.6.4,
deploys with the rolling strategy from `deploy.py`, applies the database
schemas, and publishes the public catalog before checking service readiness,
public pages, assets, catalog, guest feed and API health.
The JavaScript check compares the served `app.js` with the output of the same
minifier used by the frontend image build.
The public URL comes from Modal and appears in the job summary. The checks use
existing data and allow the AI containers to remain idle.
CD targets the `main` Modal environment. Repeated deployments to the same workspace
keep the endpoint associated with App `microtube` and Function `frontend`.

The script creates an independent Modal secret on its first run and prints the
public HTTPS URL. Home, Upload, Account and Monitor share that origin. Backend
HTTP endpoints require an internal service token. Each PostgreSQL instance, auth
and upload use at most one replica. The upload API accepts up to 16 requests
concurrently. The Modal frontend serves all four pages and scales to four
replicas with up to four concurrent requests each. Other API services scale up
to four replicas, and the two AI endpoints use up to two T4 containers each,
scaling to zero when idle. They load cached model weights offline and use
PyTorch kernels bundled with the image.
Set `MICROTUBE_GPU` in the command environment to change the GPU type.
PostgreSQL connections use Modal TCP tunnels with SCRAM passwords and verified
PostgreSQL TLS certificates. T4 reservations use a whole GPU.
Modal Python services use the Debian Trixie Python 3.13 image with OpenSSL 3.5
for HTTPS clients. This allows TLS 1.3 to negotiate `X25519MLKEM768` with
compatible endpoints. Modal manages the certificates for those HTTPS endpoints.
PostgreSQL 16 is the default without a migrated volume. PostgreSQL 18 on Modal
requires TLS 1.3 with `X25519MLKEM768` and authenticates the server with an
ML-DSA-65 certificate. Clients need support for both algorithms and use
`sslmode=verify-full` to verify the server. PostgreSQL 18 clients use SCRAM over
that verified connection with `channel_binding=disable` because libpq's
certificate-digest binding is incompatible with ML-DSA. [PostgreSQL 18 configuration](#postgresql-18-on-modal)

The deployment config allows services to scale to zero. The general CPU
and database idle window is 10 minutes. The upload processing function uses
a 60-second window. AI containers use Modal's minimum of 2 seconds.
The video API uses a CPU memory snapshot for its initialized ASGI app and
opens PostgreSQL connections when handling requests.
The Modal frontend embeds up to 24 shuffled video cards in the guest homepage
HTML from the public catalog on the media volume. Scrolling reuses the same
seed. Published thumbnails can be read from the volume by the frontend.
Uploads, edits and deletions refresh the public catalog in the background.
Modal Dict stores sessions with the same one-hour expiry across restarts.
Media, PostgreSQL and model weights persist in separate Modal Volumes v2.
Upload normalization runs in a dedicated CPU function.
Uploads trigger background indexing, with three retries for failed jobs.
AI monitor checks report deployment availability
without starting GPU containers. This is an experimental database deployment on
Modal's snapshot filesystem. The deploy command uses `--strategy rolling`.
Each database records the applied SQL revision in its volume. A normal cold
start reuses that revision. Fresh volumes and releases with changed SQL apply
the schema before serving queries, including during a rolling release.
Modal limits each HTTP request body to 4 GiB, including multipart overhead.

Compose and Modal minify JavaScript, including inline scripts, when building
frontend images. Rebuild the affected frontend after editing HTML or page-local
scripts. Changing `frontend/shared/theme.js` requires rebuilding all four
frontends. Shared CSS comes from the bind mount and updates on browser reload.
Restart consumers after shared Python changes.

Use `docker compose config --quiet` to validate configuration and
`docker compose ps` to check service health. Service contracts, storage and
indexing internals, and contributor rules are in [AGENTS.md](AGENTS.md).
