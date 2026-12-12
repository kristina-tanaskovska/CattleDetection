# VEZILKA Model Gateway — Agent Guide

Source: *Access to the Models and the Data*, AJ HACK · VEZILKA Hackathon 2026 (FCSE, 12 Dec 2026).

## TL;DR

- The gateway is a **LiteLLM proxy** exposing an **OpenAI-compatible API**.
- **No custom SDK.** Use the official `openai` Python package (`pip install openai`) or plain HTTP (`curl`/`requests`).
- One base URL, one team key, every model. Switch models by changing the `model` field.

| Setting | Value |
|---|---|
| Base URL | `https://litellm.vezilka.ai/v1` |
| Auth header | `Authorization: Bearer <api_key>` (one key per team) |
| Key env var (convention) | `VEZILKA_API_KEY` — never hard-code or commit it |
| Model selection | `model` field in the request body |

## Model catalogue

| Task | Model | Gateway `model` id | Endpoint | In → Out |
|---|---|---|---|---|
| LLM chat | Qwen4 35B A3B | `qwen4-1` | `/chat/completions` | text → text |
| Embeddings | Qwen3 Embedding 0.6B | `qwen3-embedding-0.6b` | `/embeddings` | text → vector |
| Speech-to-text | Whisper | `whisper` | `/audio/transcriptions` | audio → text |
| Speech-to-text | Moonshine Base / Tiny | ⚠ not given — check `/models` | `/audio/transcriptions` | audio → text |
| Text-to-speech | OmniVoice | `omnivoice` | `/audio/speech` | text → audio |
| OCR | dots.mocr | `dots.mocr` | `/chat/completions` (vision) | image → text |
| NER / PII | GLiNER | `gliner-ner` | `/chat/completions` | text → JSON text |
| Image gen | Qwen Image | ⚠ not given — check `/models` | `/images/generations` | text → image |
| Video gen | MiniMax-H3 | ⚠ not given — check `/models` | `/videos` | text → video |
| Music gen | YuE2 | ⚠ not given — check `/models` | `/videos` (per slide) | text → audio |

⚠ = the deck lists the model but never shows its gateway id. **Discover real ids first:**

```bash
curl -s https://litellm.vezilka.ai/v1/models -H "Authorization: Bearer $VEZILKA_API_KEY" | jq -r '.data[].id'
```
```python
print([m.id for m in client.models.list().data])
```

## Client setup (all examples below reuse this)

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="https://litellm.vezilka.ai/v1",
    api_key=os.environ["VEZILKA_API_KEY"],
)
```

Raw HTTP equivalent: `POST {BASE_URL}/<endpoint>` with headers `Authorization: Bearer $VEZILKA_API_KEY` and `Content-Type: application/json` (except audio upload, which is `multipart/form-data`).

---

## 1. LLM chat — `qwen4-1`

Qwen4 has a reasoning ("thinking") step. **Disable it** for faster answers via `chat_template_kwargs`.

```python
reply = client.chat.completions.create(
    model="qwen4-1",
    messages=[
        {"role": "system", "content": "Одговори на македонски јазик без англиски зборови."},
        {"role": "user", "content": "Што е вештачка интелигенција?"},
    ],
    extra_body={"chat_template_kwargs": {"enable_thinking": False}},
)
print(reply.choices[0].message.content)
```

```bash
curl "$BASE_URL/chat/completions" \
  -H "Authorization: Bearer $VEZILKA_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen4-1",
    "messages": [{"role": "user", "content": "Здраво!"}],
    "chat_template_kwargs": {"enable_thinking": false}
  }'
```

Notes:
- In raw JSON, `extra_body` contents go at the **top level** of the body (as above).
- A system prompt asking for Macedonian-only output keeps English words out of answers.
- Standard OpenAI params (`temperature`, `max_tokens`, `stream=True`, …) go through LiteLLM as usual.

## 2. Embeddings — `qwen3-embedding-0.6b`

```python
import numpy as np

query = "Кога треба да го платам персоналниот данок?"
docs = [
    "Персоналниот данок на доход се уплатува до 15 март.",
    "Сметката за струја се плаќа до крајот на месецот.",
]
resp = client.embeddings.create(model="qwen3-embedding-0.6b", input=[query] + docs)
vecs = np.array([d.embedding for d in resp.data])
q, D = vecs[0], vecs[1:]
scores = D @ q / (np.linalg.norm(D, axis=1) * np.linalg.norm(q))
ranked = sorted(zip(scores, docs), reverse=True)
```

```bash
curl "$BASE_URL/embeddings" -H "Authorization: Bearer $VEZILKA_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "qwen3-embedding-0.6b", "input": ["текст 1", "текст 2"]}'
```

- `input` accepts a string or a list; batch to save round-trips.
- Rank with cosine similarity (the deck's demo: correct doc scored 0.70 vs. ≤0.50 for the rest).

## 3. Speech-to-text — `whisper` (Moonshine: id via `/models`)

```python
with open("speech_clip.m4a", "rb") as audio:
    text = client.audio.transcriptions.create(model="whisper", file=audio).text
```

```bash
curl "$BASE_URL/audio/transcriptions" -H "Authorization: Bearer $VEZILKA_API_KEY" \
  -F model=whisper -F file=@speech_clip.m4a
```

- Multipart upload, **not** JSON. `.m4a` works (demo); wav/mp3 are the usual safe formats.
- Whisper transcribed Macedonian word-for-word in the demo. Moonshine Base/Tiny are smaller/faster alternatives on the same endpoint.

## 4. Text-to-speech — `omnivoice`

```python
resp = client.audio.speech.create(
    model="omnivoice",
    voice="",                 # demo passes an empty string
    input="Здраво, хакери! Јас сум вештачка интелигенција и зборувам на македонски јазик.",
    response_format="wav",
)
open("out.wav", "wb").write(resp.content)
```

```bash
curl "$BASE_URL/audio/speech" -H "Authorization: Bearer $VEZILKA_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "omnivoice", "voice": "", "input": "Здраво!", "response_format": "wav"}' \
  --output out.wav
```

- Response body is raw audio bytes, not JSON.
- `voice` is required by the OpenAI client signature; `""` uses the default voice.

## 5. OCR — `dots.mocr` (vision chat)

Send the image as a base64 data URL inside a chat message.

```python
import base64

data = base64.b64encode(open("invoice.jpg", "rb").read()).decode()
reply = client.chat.completions.create(
    model="dots.mocr",
    temperature=0,            # IMPORTANT
    messages=[{
        "role": "user",
        "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}},
            {"type": "text", "text": "Extract the text content from this image."},
        ],
    }],
)
print(reply.choices[0].message.content)
```

- **Always use `temperature=0`.** With default sampling, stray English and Chinese tokens appear in the output.
- Match the MIME type in the data URL to the file (`image/png`, `image/jpeg`).
- Output is plain text; for structured fields (invoice no., date, EDB, totals) post-process it with `qwen4-1`.

## 6. NER / personal-data detection — `gliner-ner`

Plain chat call; the reply `content` is a **JSON string** with an `entities` list.

```python
import json

reply = client.chat.completions.create(
    model="gliner-ner",
    messages=[{"role": "user", "content": "Марко Петровски живее во Битола и работи во Комерцијална банка."}],
)
entities = json.loads(reply.choices[0].message.content)["entities"]
```

Demo output (label · span · score): `person Марко Петровски 0.99`, `location Битола 0.99`, `organization Комерцијална банка 0.97`.

- Print one raw response first to confirm the exact key names per entity before you parse fields.
- Useful for PII redaction: replace spans before sending text to other models or storing it.

## 7. Image generation — Qwen Image (id via `/models`)

Not demoed in the deck; standard OpenAI images API:

```python
resp = client.images.generate(model="<qwen-image-id>", prompt="Охридско езеро на зајдисонце", size="1024x1024")
img = resp.data[0]
# img.b64_json or img.url, depending on what the gateway returns
```

## 8. Video / music generation — MiniMax-H3, YuE2 (ids via `/models`)

Not demoed. Endpoint `/videos` follows the OpenAI/LiteLLM async video API: create a job, poll it, download the content.

```bash
# 1. create
curl "$BASE_URL/videos" -H "Authorization: Bearer $VEZILKA_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "<minimax-id>", "prompt": "Камера лета над Скопје"}'
# -> returns {"id": "...", "status": "queued", ...}

# 2. poll until status == "completed"
curl "$BASE_URL/videos/<id>" -H "Authorization: Bearer $VEZILKA_API_KEY"

# 3. download
curl "$BASE_URL/videos/<id>/content" -H "Authorization: Bearer $VEZILKA_API_KEY" --output out.mp4
```

Python (`openai` ≥ 2.x exposes `client.videos`):

```python
video = client.videos.create_and_poll(model="<minimax-id>", prompt="Камера лета над Скопје")
if video.status == "completed":
    client.videos.download_content(video.id).write_to_file("out.mp4")
```

- YuE2 (music) is listed on `/videos` in the deck even though it outputs audio — verify the endpoint and output format with one test call.
- Expect long generation times; poll with a back-off, don't block on a single request.

---

## Agent checklist

1. Read the key from `VEZILKA_API_KEY`; fail fast if missing.
2. Call `/models` once and cache the ids; don't guess ⚠ ids.
3. `qwen4-1`: pass `chat_template_kwargs.enable_thinking=false` unless you need reasoning.
4. `dots.mocr`: `temperature=0`, base64 data URL image.
5. `gliner-ner`: `json.loads(content)["entities"]`.
6. Audio in = multipart upload; audio out = raw bytes.
7. Video/music = async job → poll → download.
8. Errors come back in OpenAI format (`401` bad key, `404`/`400` unknown model, `429` rate limit) — retry `429`/`5xx` with back-off.

## Help

Discord: `discord.gg/rFVVHZ2tFF` · Datasets catalogue: https://vezilka.ai/hackathon/datasets/
