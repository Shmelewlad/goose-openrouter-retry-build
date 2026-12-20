# Goose Desktop v1.64.0 — OpenRouter SSE Retry

This build recipe targets upstream Goose v1.64.0 and applies the OpenRouter SSE retry patch plus a v1.64.0 finalizer.

## Retry behavior

- Up to 10 retries by default (11 total requests including the first attempt).
- Linear delays: 5, 10, 15, …, 50 seconds.
- Retry-After is a lower bound: it can lengthen the configured delay but can never shorten it.
- A live status is shown in Goose Desktop while waiting, for example: OpenRouter: повтор 2/10 через 10 сек.
- Retry stops permanently after any raw text, reasoning, or partial tool-call output starts, to prevent duplicate text and side effects.
- Settings remain configurable in the Goose config.yaml file:
  - OPENROUTER_MAX_RETRIES
  - OPENROUTER_RETRY_INITIAL_DELAY_MS
  - OPENROUTER_RETRY_INCREMENT_MS
  - OPENROUTER_RETRY_MAX_DELAY_MS

## Build

A push to main that changes the workflow, patch, or finalizer starts GitHub Actions automatically. The Windows Desktop folder is uploaded as the artifact Goose-win32-x64-openrouter-retry-v1.64.0.

The workflow checks patch applicability and verifies the retry delay/progress code before running Rust tests and compiling the Windows Desktop package.
