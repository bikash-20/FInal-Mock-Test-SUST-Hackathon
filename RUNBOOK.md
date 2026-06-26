# RUNBOOK — QueueStorm Investigator

Operational runbook for the on-call engineer during the SUST Codex 2026 Preliminary window.

---

## 1. Service overview

| Item | Value |
|---|---|
| Framework | FastAPI 0.115 + uvicorn (ASGI) |
| Python | 3.12-slim |
| Process | 2 workers, single uvicorn instance |
| Bind | `0.0.0.0:8000` |
| PID 1 | `tini` (forwards signals, reaps zombies) |
| User | UID 1001 (`app`), non-root |
| Image size | ~130–150 MB |
| Healthcheck | `curl -fsS http://127.0.0.1:8000/health` every 15 s |

---

## 2. Endpoints

* `GET /health` → 200 (healthy) or 503 (degraded)
* `POST /analyze-ticket` → 200 (always, with fallback) or 400/422 (bad input)
* `GET /docs` → Swagger UI
* `GET /openapi.json` → OpenAPI 3.1 schema

---

## 3. Common alerts & responses

### 3.1 `/health` returns 503

`/health` flips to 503 if **either** of the following is true:

1. `rss_mb > HEALTH_MEM_MAX_MB` (default 350 MB) — usually a leak; capture a memory profile.
2. `strategy_ok = false` — the `select_strategy()` factory raised. Inspect logs for `health_strategy_factory_failed`.

The body is always JSON; grep `request_id` for the failing request.

### 3.2 Latency spike (> 100 ms p95)

The rule-based engine is sub-ms; spikes are usually:

* **Cold cache eviction storm** — `IDEMPOTENCY_MAX` is too small. Raise it (env) and restart.
* **Garbage regex backtracking** — extremely unlikely with the curated pattern banks. If you see it, capture a `py-spy dump` of the worker and attach to the incident.
* **GC pause** — increase `WORKERS` to spread load; the rule-based engine has no I/O so multiple workers don't contend.

### 3.3 Repeated 400 / 422 errors

Inspect `request_validation_failed` log lines. The most common causes:

* `complaint` is empty or missing → caller bug.
* `transaction_history[].amount` is negative → caller bug (model has `ge=0`).
* Wrong content-type → caller should send `application/json`.

### 3.4 The classifier returns `case_type=other` for everything

This is the **fallback path**. Check:

1. Did the safety inspector flag the complaint? Look for `injection_detected`, `credential_disclosure` in `reason_codes`.
2. Is the complaint empty after redaction? (Shouldn't happen — redaction happens on output only.)
3. Is `transaction_history` empty? Without history, we can't compute a verdict and the case type may stay `other`/`payment_failed` based on cues alone.

### 3.5 Adversarial / abusive traffic

The safety inspector marks `human_review_required=true` and appends reason codes (`injection:ignore_directive`, `credential:pin_disclosure`, `phishing_signal`). The classifier **does not** stop responding — it returns a 200 with safe templated strings. To detect abuse, alert on:

```
log:"reason_codes" log:"injection:ignore_directive" | count by ticket_id
```

---

## 4. Logs

* **Format**: `LOG_JSON=1` (default in container) → one JSON object per event on stdout.
* **Per-request correlation**: every line includes `request_id` (from the `x-request-id` header) and `ticket_id` (bound when the body is parsed).
* **Useful queries**:

```bash
# all events for a single ticket
journalctl CONTAINER_ID=… | jq 'select(.ticket_id == "T-2026-0001")'

# all injection attempts
… | jq 'select(.reason_codes[]? | startswith("injection:"))'

# health degradations
… | jq 'select(.event == "health_degraded")'
```

---

## 5. Deploy / rollback

### Deploy (new image)

```bash
docker pull registry.example.com/queuestorm-investigator:1.0.0
docker run -d --name queuestorm \
  -p 8000:8000 \
  -e CLASSIFIER_BACKEND=rule \
  -e LOG_JSON=1 \
  -e HEALTH_MEM_MAX_MB=350 \
  registry.example.com/queuestorm-investigator:1.0.0
```

### Rollback

```bash
docker stop queuestorm && docker rm queuestorm
docker run -d --name queuestorm \
  -p 8000:8000 \
  registry.example.com/queuestorm-investigator:0.9.9   # previous tag
```

The image is self-contained — no external DB, no message broker. Cache is process-local; rolling restart clears it (intentional).

---

## 6. Configuration matrix

| Env | Default | When to change |
|---|---|---|
| `HOST` | `0.0.0.0` | Behind a reverse proxy? Leave at `0.0.0.0` so the proxy can reach it. |
| `PORT` | `8000` | If the rubric's harness expects a different port. |
| `WORKERS` | `2` | Rule-based engine is CPU-bound; ~1 worker per core. |
| `CLASSIFIER_BACKEND` | `rule` | Do **not** set to `llm` in preliminary round; the stub falls back to rules anyway. |
| `LOG_JSON` | `1` | Set to `0` for local dev to get colored console output. |
| `HEALTH_MEM_MAX_MB` | `350` | Lower for tighter resource budgets; raise if the container legitimately needs more. |
| `REQUEST_BUDGET_MS` | `15000` | Informational only; no hard kill. |
| `IDEMPOTENCY_MAX` | `2048` | Increase if you see cache-thrash; decrease to bound memory. |
| `IDEMPOTENCY_TTL_SEC` | `600` | Decrease if the harness retried with a *different* ticket_id (shouldn't, but…); increase if you have plenty of RAM. |

---

## 7. Performance budget

| Metric | Target | Notes |
|---|---|---|
| Cold start | < 1.5 s | Multi-stage slim image. |
| p50 latency (`/analyze-ticket`) | < 5 ms | No I/O. |
| p95 latency (`/analyze-ticket`) | < 15 ms | Adversarial regex still bounded. |
| RSS | < 200 MB | psutil `memory_info().rss` after warm-up. |
| Image size | < 150 MB | After multi-stage prune. |

If any metric drifts, file a ticket with a `py-spy dump --pid $(pgrep -f uvicorn)` attached.
