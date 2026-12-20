from pathlib import Path

ROOT = Path(".")

def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected exactly one match, found {count}")
    return text.replace(old, new, 1)

path = ROOT / "crates/oi-kit-providers/src/openrouter.rs"
source = path.read_text(encoding="utf-8")

source = replace_once(source, "use futures::{stream, StreamExt};", "use futures::StreamExt;", "futures import")
source = replace_once(
    source,
    "use crate::conversation::message::Message;",
    "use crate::conversation::message::{Message, SystemNotificationType};",
    "message imports"
)
source = replace_once(
    source,
    "    #[serde(skip)]\n    api_client: ApiClient,\n    supports_streaming:",
    "    #[serde(skip)]\n    api_client: Arc<ApiClient>,\n    supports_streaming:",
    "OpenRouter ApiClient field"
)
source = replace_once(
    source,
    "        Self {\n            api_client,\n            supports_streaming: true,",
    "        Self {\n            api_client: Arc::new(api_client),\n            supports_streaming: true,",
    "OpenRouter ApiClient constructor"
)

post_start = source.index("    async fn post_chat_completions(")
post_end_marker = "\n    }\n\n    /// Retry an OpenAI-compatible SSE failure"
post_end = source.index(post_end_marker, post_start) + len("\n    }")
post_replacement = '''    async fn post_chat_completions(
        api_client: &ApiClient,
        model_config: &ModelConfig,
        payload: &Value,
    ) -> Result<reqwest::Response, ProviderError> {
        let response = api_client
            .request("api/v1/chat/completions")
            .model_headers(model_config)?
            .streaming(true)
            .response_post(payload)
            .await?;
        handle_status(response).await
    }'''
source = source[:post_start] + post_replacement + source[post_end:]

retry_start = source.index("    async fn stream_with_sse_retry(")
retry_end_marker = "\n}\n\nasync fn sleep_openrouter_retry"
retry_end = source.index(retry_end_marker, retry_start)
retry_replacement = r'''    fn stream_with_sse_retry(
        &self,
        model_config: &ModelConfig,
        initial_payload: &Value,
        sent_reasoning_disable: bool,
    ) -> Result<MessageStream, ProviderError> {
        let api_client = Arc::clone(&self.api_client);
        let model_config = model_config.clone();
        let retry_config = <Self as Provider>::retry_config(self);
        let mut payload = initial_payload.clone();

        let retry_stream = async_stream::try_stream! {
            let mut retries = 0usize;
            let mut reasoning_downgraded = false;

            'retry: loop {
                let mut log = start_log(&model_config, &payload)?;
                let mut response = None;
                match Self::post_chat_completions(
                    &api_client,
                    &model_config,
                    &payload,
                ).await {
                    Ok(value) => response = Some(value),
                    Err(error)
                        if sent_reasoning_disable
                            && !reasoning_downgraded
                            && is_mandatory_reasoning_error(&error) =>
                    {
                        let _ = log.error(&error);
                        payload["reasoning"] = json!({ "effort": "low" });
                        reasoning_downgraded = true;
                        tracing::debug!(
                            "OpenRouter requires reasoning; retrying with low reasoning effort"
                        );
                        continue 'retry;
                    }
                    Err(error) => {
                        let _ = log.error(&error);
                        if should_retry(&error, &retry_config)
                            && retries < retry_config.max_retries()
                        {
                            retries += 1;
                            let delay = openrouter_retry_delay(
                                &retry_config,
                                retries,
                                &error,
                                None,
                            );
                            tracing::warn!(
                                retry = retries,
                                max_retries = retry_config.max_retries(),
                                ?delay,
                                %error,
                                "OpenRouter request failed before streaming; retrying"
                            );
                            yield (
                                Some(openrouter_retry_progress_message(
                                    retries,
                                    retry_config.max_retries(),
                                    delay,
                                )),
                                None,
                            );
                            sleep_openrouter_retry(delay).await;
                            continue 'retry;
                        }
                        Err(error)?;
                    }
                }
                let response = response.expect("successful OpenRouter response must be present");

                let retry_after =
                    crate::http_status::extract_retry_after(response.headers(), None);
                let output_started = Arc::new(AtomicBool::new(false));
                let mut response_stream = stream_openai_compat_with_output_observer(
                    response,
                    log,
                    Some(output_started.clone()),
                )?;
                let mut pre_output = Vec::new();

                while let Some(item) = response_stream.next().await {
                    match item {
                        Ok((None, usage)) => {
                            pre_output.push((None, usage));
                        }
                        Ok((Some(message), usage)) => {
                            for buffered in pre_output.drain(..) {
                                yield buffered;
                            }

                            yield (Some(message), usage);
                            while let Some(next) = response_stream.next().await {
                                yield next?;
                            }
                            break 'retry;
                        }
                        Err(error) => {
                            let error =
                                classify_openrouter_stream_error(error, retry_after);
                            let model_output_started =
                                output_started.load(Ordering::Acquire);
                            let retryable =
                                is_retryable_openrouter_stream_error(&error);

                            if !model_output_started
                                && retryable
                                && retries < retry_config.max_retries()
                            {
                                retries += 1;
                                let delay = openrouter_retry_delay(
                                    &retry_config,
                                    retries,
                                    &error,
                                    retry_after,
                                );
                                tracing::warn!(
                                    retry = retries,
                                    max_retries = retry_config.max_retries(),
                                    ?delay,
                                    %error,
                                    "OpenRouter SSE failed before assistant output; retrying"
                                );

                                yield (
                                    Some(openrouter_retry_progress_message(
                                        retries,
                                        retry_config.max_retries(),
                                        delay,
                                    )),
                                    None,
                                );
                                sleep_openrouter_retry(delay).await;
                                continue 'retry;
                            }

                            if model_output_started && retryable {
                                tracing::warn!(
                                    %error,
                                    "OpenRouter SSE failed after model output started; not retrying to avoid duplicate output or tool execution"
                                );
                            }
                            Err(error)?;
                        }
                    }
                }

                for buffered in pre_output {
                    yield buffered;
                }
                break 'retry;
            }
        };

        Ok(Box::pin(retry_stream))
    }'''
source = source[:retry_start] + retry_replacement + source[retry_end:]

source = replace_once(
    source,
    "        self.stream_with_sse_retry(model_config, &payload, sent_reasoning_disable)\n            .await",
    "        self.stream_with_sse_retry(model_config, &payload, sent_reasoning_disable)",
    "lazy OpenRouter stream return"
)

sleep_anchor = '''async fn sleep_openrouter_retry(delay: Duration) {
    let skip_backoff = std::env::var("GOOSE_PROVIDER_SKIP_BACKOFF")
        .unwrap_or_default()
        .parse::<bool>()
        .unwrap_or(false);
    if skip_backoff {
        tracing::info!("Skipping OpenRouter retry delay due to GOOSE_PROVIDER_SKIP_BACKOFF");
    } else {
        tracing::info!(?delay, "Waiting before OpenRouter retry");
        tokio::time::sleep(delay).await;
    }
}
'''
helpers = sleep_anchor + r'''
fn openrouter_retry_delay(
    config: &RetryConfig,
    attempt: usize,
    error: &ProviderError,
    retry_after: Option<Duration>,
) -> Duration {
    let provider_delay = match error {
        ProviderError::RateLimitExceeded {
            retry_delay: Some(delay),
            ..
        } => *delay,
        _ => Duration::ZERO,
    };

    config
        .delay_for_attempt(attempt)
        .max(provider_delay)
        .max(retry_after.unwrap_or_default())
}

fn openrouter_retry_progress_message(
    attempt: usize,
    max_retries: usize,
    delay: Duration,
) -> Message {
    let total_millis = delay.as_millis();
    let seconds = if total_millis % 1_000 == 0 {
        (total_millis / 1_000).to_string()
    } else {
        format!("{:.1}", delay.as_secs_f64())
    };

    Message::assistant().with_system_notification(
        SystemNotificationType::ProgressMessage,
        format!("OpenRouter: повтор {attempt}/{max_retries} через {seconds} сек."),
    )
}
'''
source = replace_once(source, sleep_anchor, helpers, "retry delay/progress helpers")

test_anchor = '''    #[tokio::test]
    async fn stream_retries_rate_limit_sse_before_first_message() {'''
tests = r'''    #[test]
    fn retry_after_is_a_minimum_and_cannot_shorten_linear_backoff() {
        let config = RetryConfig::new(10, 5_000, 2.0, 50_000)
            .linear_backoff(5_000)
            .without_jitter();
        let error = ProviderError::RateLimitExceeded {
            details: "Provider returned error".to_string(),
            retry_delay: Some(Duration::from_secs(1)),
        };

        assert_eq!(
            openrouter_retry_delay(&config, 1, &error, None),
            Duration::from_secs(5)
        );
        assert_eq!(
            openrouter_retry_delay(&config, 2, &error, Some(Duration::from_secs(12))),
            Duration::from_secs(12)
        );
    }

    #[test]
    fn retry_progress_message_is_a_non_transcript_progress_notification() {
        let message = openrouter_retry_progress_message(2, 10, Duration::from_secs(10));
        assert_eq!(message.content.len(), 1);
        match &message.content[0] {
            crate::conversation::message::MessageContent::SystemNotification(notification) => {
                assert_eq!(
                    notification.notification_type,
                    SystemNotificationType::ProgressMessage
                );
                assert_eq!(notification.msg, "OpenRouter: повтор 2/10 через 10 сек.");
            }
            other => panic!("expected a progress notification, got {other:?}"),
        }
    }

    #[tokio::test]
    async fn stream_retries_rate_limit_sse_before_first_message() {'''
source = replace_once(source, test_anchor, tests, "OpenRouter regression tests")

# The provider now returns a lazy stream: requests start when it is polled.
# Drain these legacy request-shape tests before inspecting the mock server.
def drain_stream_in_test(source: str, function_name: str) -> str:
    marker = f"    async fn {function_name}() {{"
    start = source.index(marker)
    next_test = source.find("\\n    #[tokio::test]", start)
    if next_test < 0:
        next_test = source.find("\\n    const MODEL_IN_CATALOG", start)
    if next_test < 0:
        raise RuntimeError(f"{function_name}: could not find test boundary")
    test_source = source[start:next_test]
    old = """        let _stream = provider
            .stream(&config, "system", &[Message::user().with_text("hi")], &[])
            .await
            .unwrap();"""
    new = """        let mut stream = provider
            .stream(&config, "system", &[Message::user().with_text("hi")], &[])
            .await
            .unwrap();
        while let Some(item) = stream.next().await {
            item.unwrap();
        }"""
    test_source = replace_once(test_source, old, new, f"{function_name} lazy stream drain")
    return source[:start] + test_source + source[next_test:]

source = drain_stream_in_test(
    source, "stream_downgrades_reasoning_disable_on_mandatory_endpoint"
)
source = drain_stream_in_test(
    source, "stream_does_not_set_transforms_field"
)


path.write_text(source, encoding="utf-8")
print("OpenRouter retry hotfix applied: Retry-After lower bound + live Desktop progress status.")
