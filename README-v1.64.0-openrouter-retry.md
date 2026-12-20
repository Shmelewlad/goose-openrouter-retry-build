# Goose Desktop v1.64.0 — OpenRouter SSE Retry + reasoning-context fix

This build recipe targets upstream Goose v1.64.0 and applies the OpenRouter SSE retry patch, its v1.64.0 finalizer, and a model-agnostic reasoning-details round-trip fix.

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

## Cross-model reasoning continuation fix

- Streaming `reasoning_details` chunks are preserved in metadata attached to the assistant tool call instead of being accumulated and discarded.
- The OpenRouter adapter replays the original `reasoning_details` on the next assistant request for any OpenRouter model that returns `reasoning_details` (including Recursive/Flint, DeepSeek, Qwen, and other reasoning families).
- HTTP errors retain bounded diagnostic fields (`error.code`, `metadata.provider_name`, `metadata.provider_code`, and `metadata.error_type`). Raw provider payloads are not copied into the visible error.
- Regression tests cover the streaming parser, cross-model OpenRouter replay, and HTTP error diagnostics.

## Build

A push to `main` or a `fix/**` branch that changes the workflow, retry patch, or finalizers starts GitHub Actions automatically. The Windows Desktop folder is uploaded as the artifact Goose-win32-x64-openrouter-retry-reasoning-v1.64.0.

The workflow checks patch applicability, verifies the retry and reasoning-continuation code, runs the focused Rust regression tests, then builds the Windows Desktop package.
