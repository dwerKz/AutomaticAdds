# Pipeline Video Ads

Streamlit app that turns a product URL, a white-background product photo and a voice reference into
N vertical UGC ads (1080x1350, 4:5, 5 s clips, 1.5x final speed). English image/video prompts and English voice-over.

## Screenshots

Demo data: drawn frames and a test tone.

![Ad plan](docs/screenshots/03-plan-ads.png)
![Clip review](docs/screenshots/06-videos.png)
![Final ads](docs/screenshots/07-ads.png)

All screens are in [`docs/screenshots`](docs/screenshots).

## Run

    cp .env.example .env        # set ADMIN_PASSWORD and the provider keys
    pip install -r requirements.txt
    streamlit run app.py

Or with Docker: `docker compose up --build`. ffmpeg comes with the Python dependencies.

Providers: `GEMINI_API_KEY` (images and video) or the custom HTTP endpoints. Voice: `ELEVENLABS_API_KEY`
(the uploaded reference is cloned, or set `ELEVENLABS_VOICE_ID`) or a custom `TTS_API_URL`
(see `docs/provider-contract.md`). `OPENAI_API_KEY` is optional: without it, template scripts are used.

## How a campaign runs

1. **Product**: product URL, photo and voice reference give the creative package (N hooks, 2N body
   frames). Type the product name and description if the page cannot be read. The last session is saved
   automatically and can be resumed.
2. **Images & Videos**, step 1: voice-overs, then start frames. The voice must end inside the ad: it is
   time-stretched a little, or its script changes by a sentence. Redo any frame you do not like.
3. **Images & Videos**, step 2: videos. Watch them; redo any clip. A clip that fails the automatic checks is kept
   and waits for you to accept or redo it, instead of being paid again.
4. **Ads**: pick a remix variant, assemble with captions, approve each final ad.
5. **Export**. Without generated media, a prompts-only package can still be approved and exported.

Saved versions reopen in **Projects**, which also shows the disk used by cached media and can delete old files.
**Batch Jobs** sends start frames to the Gemini Batch API and imports the results.

Generation runs in the background with a progress table: clicks and page refreshes do not stop it. An item
the provider refuses is reported by name and the others are kept. Rate limits are waited out.

## Money and safety

- `COST_IMAGE`, `COST_VIDEO`, `COST_TTS` give an estimate; `BUDGET_LIMIT` caps the spend per product.
- A paid request is repeated only if it surely was not processed (not connected, 429, 503).
- With only a Gemini key, every clip is also checked for product identity (`GEMINI_VISION_MODEL`, empty = off).
- `ALLOW_MINORS=false` (default): Gemini does not accept images with minors in the EEA, Switzerland and the UK.
- `VIDEO_FIT=crop|pad`: Gemini delivers 9:16; crop cuts top and bottom, pad keeps everything.
- `OUTPUT_FORMAT=4:5|9:16`: 9:16 (Reels, TikTok) uses the Gemini clip without cropping.
- The export ZIP never contains the voice reference.
- After five wrong passwords, that user is locked for five minutes for that client address.

Known limit: captions are timed on the pauses of the voice, not word by word.

## Test

    pip install -r requirements-dev.txt
    pytest

Tests use fake providers: no paid API calls.

## Layout

    app.py                 entry point: login, sidebar, pages
    video_ads/
        config.py          settings (.env)
        retry.py, files.py shared helpers
        analytics.py       ad performance analysis
        domain/            Campaign and Ad models, hook/body matching
        content/           prompts and scripts, rules, claims, product lock, repair
        providers/         Gemini, Gemini Batch, custom HTTP, image/video/voice
        generation/        orchestration, ad assembly, run state, budget
        media/             ffmpeg probe and assembly, images, subtitles
        quality/           package, script, audio, video and visual QA
        storage/           SQLite, asset registry, approvals, audit log
        export/            manifest, ZIP, integrity
        sources/           product page reader
        ui/                one module per page, theme
    tests/
    docs/

Runtime data lives in `data/` (database, generated assets, saved inputs, audit log).
CI: `.github/workflows/tests.yml`. Caption font: DejaVu Sans Bold (licence next to it).

## License

MIT, see [`LICENSE`](LICENSE). The caption font (DejaVu Sans Bold) has its own license next to it.

Interface fonts: Instrument Sans and Bricolage Grotesque, in `static/` with their licenses. Theme: `.streamlit/config.toml`.
