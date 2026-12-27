# Provider Contract (legacy/custom HTTP providers)

The app never fabricates media. Providers may return a direct URL/base64 payload or an asynchronous job.

## Image
Request fields: `model`, `prompt`, `width=1080`, `height=1350`, `size`, `aspect_ratio=4:5`, `reference_image_base64`.
Accepted response keys: `url`, `image_url`, `download_url`, `output_url`, `base64`, `data`, `id`, `status`.

## Video
Request fields: `model`, `prompt`, `negative_prompt`, `image_base64`, `duration=5` (also sent as `duration_seconds`), `width=1080`, `height=1350`, `resolution`, `aspect_ratio=4:5`. When a repair is needed the corrective instruction is appended to `prompt` (the legacy contract has no conversation state).
Accepted response keys: `url`, `video_url`, `download_url`, `output_url`, `base64`, `data`, `id`, `status`.

## TTS
Request fields: `model`, `text`, `language=ro`, `speed` (= `TTS_GENERATION_SPEED`, default 1.0; the final 1.5x is applied once at assembly), `reference_audio_base64`.
Accepted response keys: `url`, `audio_url`, `download_url`, `output_url`, `base64`, `data`, `id`, `status`.

If a provider uses different names, configure/extend the adapter rather than pretending the response is successful.

Errors: HTTP 4xx other than 408/409/425/429 are not retried (they cannot succeed on retry); 408/409/425/429/5xx and network errors are retried with backoff. API keys are sent as `Authorization: Bearer` and are redacted from error messages.
