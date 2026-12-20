from pathlib import Path

ROOT = Path(".")
REASONING_DETAILS_KEY = "reasoning_details"


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected exactly one match, found {count}")
    return text.replace(old, new, 1)


# 1. Preserve OpenRouter reasoning_details when assembling streaming tool calls.
path = ROOT / "crates/oi-kit-provider-types/src/formats/openai.rs"
source = path.read_text(encoding="utf-8")

unused_metadata = '''                let _metadata: Option<ProviderMetadata> = if !accumulated_reasoning.is_empty() {
                    let mut map = ProviderMetadata::new();
                    map.insert("reasoning_details".to_string(), json!(accumulated_reasoning));
                    Some(map)
                } else {
                    None
                };

'''
source = replace_once(
    source,
    unused_metadata,
    "",
    "remove unused streaming reasoning metadata"
)

old_tool_metadata = '''                        let metadata = if let Some(sig) = &last_signature {
                            let mut combined = extra_fields.clone().unwrap_or_default();
                            combined.insert(
                                GEMINI_THOUGHT_SIGNATURE_KEY.to_string(),
                                json!(sig)
                            );
                            Some(combined)
                        } else {
                            extra_fields.as_ref().filter(|m| !m.is_empty()).cloned()
                        };
'''
new_tool_metadata = '''                        // Keep provider reasoning payloads on the assistant tool call.
                        // OpenRouter needs the original reasoning_details on the next
                        // request; the OpenRouter adapter lifts this metadata back onto
                        // the assistant message without interpreting or modifying it.
                        let metadata = {
                            let mut combined = extra_fields.clone().unwrap_or_default();
                            if !accumulated_reasoning.is_empty() {
                                combined.insert(
                                    "reasoning_details".to_string(),
                                    json!(accumulated_reasoning.clone()),
                                );
                            }
                            if let Some(sig) = &last_signature {
                                combined.insert(
                                    GEMINI_THOUGHT_SIGNATURE_KEY.to_string(),
                                    json!(sig),
                                );
                            }
                            (!combined.is_empty()).then_some(combined)
                        };
'''
source = replace_once(
    source,
    old_tool_metadata,
    new_tool_metadata,
    "preserve reasoning_details on streamed tool requests"
)

streaming_test_anchor = '''    #[tokio::test]
    async fn test_streaming_reports_first_content_time_for_tool_call() {'''
streaming_test = r'''    #[tokio::test]
    async fn streaming_preserves_reasoning_details_on_tool_request() {
        let response_lines = [
            r#"data: {"id":"chatcmpl-r","model":"recursive/flint-v1.1:free","choices":[{"index":0,"delta":{"role":"assistant","reasoning_details":[{"type":"reasoning.text","text":"Thinking step"},{"type":"reasoning.encrypted","data":"opaque-signature"}]},"finish_reason":null}]}"#,
            r#"data: {"id":"chatcmpl-r","model":"recursive/flint-v1.1:free","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_r","type":"function","function":{"name":"shell","arguments":"{\"command\":\"pwd\"}"}}]},"finish_reason":null}]}"#,
            r#"data: {"id":"chatcmpl-r","model":"recursive/flint-v1.1:free","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}"#,
            "data: [DONE]",
        ]
        .join("\n");

        let requests = collect_streamed_tool_requests(&response_lines).await;
        assert_eq!(requests.len(), 1);
        let metadata = requests[0]
            .metadata
            .as_ref()
            .expect("tool request should carry provider metadata");
        let actual = metadata
            .get("reasoning_details")
            .expect("streamed reasoning_details must not be discarded");
        assert_eq!(
            actual,
            &json!([
                {"type": "reasoning.text", "text": "Thinking step"},
                {"type": "reasoning.encrypted", "data": "opaque-signature"}
            ])
        );
    }

    #[tokio::test]
    async fn test_streaming_reports_first_content_time_for_tool_call() {'''
source = replace_once(
    source,
    streaming_test_anchor,
    streaming_test,
    "streaming reasoning_details regression test"
)
path.write_text(source, encoding="utf-8")


# 2. Replay the preserved reasoning_details for every OpenRouter model, not just Gemini.
path = ROOT / "crates/oi-kit-providers/src/openrouter.rs"
source = path.read_text(encoding="utf-8")

old_compatibility = '''fn apply_gemini_compatibility(model_name: &str, payload: &mut Value, messages: &[Message]) {
    if is_gemini_model(model_name) {
        escape_gemini_schema_ref_keys_in_tool_responses(payload);
        openrouter_format::add_reasoning_details_to_request(payload, messages);
    }
}
'''
new_compatibility = '''fn apply_openrouter_compatibility(model_name: &str, payload: &mut Value, messages: &[Message]) {
    if is_gemini_model(model_name) {
        escape_gemini_schema_ref_keys_in_tool_responses(payload);
    }

    // reasoning_details is an OpenRouter continuation field for reasoning models.
    // It must be replayed for any OpenRouter reasoning model that returned this field.
    openrouter_format::add_reasoning_details_to_request(payload, messages);
}
'''
source = replace_once(
    source,
    old_compatibility,
    new_compatibility,
    "replay reasoning_details for all OpenRouter model families"
)
source = source.replace(
    "apply_gemini_compatibility",
    "apply_openrouter_compatibility",
)

openrouter_test_anchor = '''    #[test]
    fn metadata_includes_openrouter_parameters_config_key() {'''
openrouter_test = r'''    #[test]
    fn reasoning_details_are_replayed_for_multiple_openrouter_model_families() {
        let expected = json!([
            {"type": "reasoning.text", "text": "Thinking step"},
            {"type": "reasoning.encrypted", "data": "opaque-signature"}
        ]);
        let response = json!({
            "choices": [{
                "message": {
                    "content": null,
                    "tool_calls": [{
                        "id": "call_r",
                        "type": "function",
                        "function": {
                            "name": "shell",
                            "arguments": "{\"command\":\"pwd\"}"
                        }
                    }],
                    "reasoning_details": expected.clone()
                }
            }]
        });
        let message = openrouter_format::response_to_message(&response).unwrap();

        // Generic behavior: replay for any OpenRouter model returning this field.
        for model_name in [
            "recursive/flint-v1.1:free",
            "deepseek/deepseek-r1",
            "qwen/qwq-32b",
            "anthropic/claude-sonnet-4.5",
        ] {
            let mut payload = json!({
                "messages": [{
                    "role": "assistant",
                    "content": null,
                    "tool_calls": [{
                        "id": "call_r",
                        "type": "function",
                        "function": {
                            "name": "shell",
                            "arguments": "{\"command\":\"pwd\"}"
                        }
                    }]
                }]
            });

            apply_openrouter_compatibility(
                model_name,
                &mut payload,
                &[message.clone()],
            );

            assert_eq!(
                payload["messages"][0]["reasoning_details"],
                expected,
                "reasoning_details must be replayed for {model_name}"
            );
        }
    }

    #[test]
    fn metadata_includes_openrouter_parameters_config_key() {'''
source = replace_once(
    source,
    openrouter_test_anchor,
    openrouter_test,
    "cross-model OpenRouter reasoning_details regression test"
)
path.write_text(source, encoding="utf-8")


# 3. Preserve useful, bounded provider diagnostic fields in HTTP error messages.
path = ROOT / "crates/oi-kit-providers/src/http_status.rs"
source = path.read_text(encoding="utf-8")

diagnostic_helper_anchor = '''pub fn map_http_error_to_provider_error(
    status: StatusCode,
    payload: Option<Value>,
    url: &str,
) -> ProviderError {
    map_http_error(status, payload, url, None)
}

'''
diagnostic_helper = '''pub fn map_http_error_to_provider_error(
    status: StatusCode,
    payload: Option<Value>,
    url: &str,
) -> ProviderError {
    map_http_error(status, payload, url, None)
}

// Include a small allowlist of provider diagnostics in the visible error.
// Deliberately omit metadata.raw and the rest of the response body.
fn safe_diagnostic_value(value: &Value) -> Option<String> {
    let raw = value
        .as_str()
        .map(str::to_string)
        .or_else(|| value.as_i64().map(|n| n.to_string()))
        .or_else(|| value.as_u64().map(|n| n.to_string()))?;
    let cleaned: String = raw
        .chars()
        .filter(|character| !character.is_control())
        .take(160)
        .collect();
    (!cleaned.is_empty()).then_some(cleaned)
}

fn provider_diagnostic_suffix(payload: Option<&Value>) -> String {
    let Some(error) = payload.and_then(|value| value.get("error")) else {
        return String::new();
    };
    let mut fields = Vec::new();

    if let Some(value) = error.get("code").and_then(safe_diagnostic_value) {
        fields.push(format!("error_code={value}"));
    }
    if let Some(metadata) = error.get("metadata") {
        for (key, label) in [
            ("provider_name", "provider"),
            ("provider_code", "provider_code"),
            ("error_type", "error_type"),
        ] {
            if let Some(value) = metadata.get(key).and_then(safe_diagnostic_value) {
                fields.push(format!("{label}={value}"));
            }
        }
    }

    if fields.is_empty() {
        String::new()
    } else {
        format!(" [provider diagnostics: {}]", fields.join(", "))
    }
}

'''
source = replace_once(
    source,
    diagnostic_helper_anchor,
    diagnostic_helper,
    "bounded provider diagnostic helper"
)

old_message_format = '''        format!("{message}{}", request_id_message_suffix(request_id))
'''
new_message_format = '''        format!(
            "{message}{}{}",
            provider_diagnostic_suffix(payload.as_ref()),
            request_id_message_suffix(request_id)
        )
'''
source = replace_once(
    source,
    old_message_format,
    new_message_format,
    "include provider diagnostics in HTTP errors"
)

http_test_anchor = '''    fn error_payload<const N: usize>(fields: [(&str, Value); N]) -> Value {'''
http_test = r'''    #[test]
    fn http_error_includes_provider_diagnostics_without_raw_response() {
        let payload = json!({
            "error": {
                "code": 400,
                "message": "Provider returned error",
                "metadata": {
                    "provider_name": "Recursive",
                    "provider_code": "FLINT_INVALID_REASONING",
                    "error_type": "invalid_request",
                    "raw": "do not copy raw provider payload into the user-facing error"
                }
            }
        });

        let error = map_http_error_to_provider_error(
            StatusCode::BAD_REQUEST,
            Some(payload),
            "https://openrouter.ai/api/v1/chat/completions",
        );
        let message = error.to_string();

        assert!(message.contains("provider=Recursive"), "got: {message}");
        assert!(
            message.contains("provider_code=FLINT_INVALID_REASONING"),
            "got: {message}"
        );
        assert!(message.contains("error_type=invalid_request"), "got: {message}");
        assert!(message.contains("error_code=400"), "got: {message}");
        assert!(
            !message.contains("do not copy raw provider payload"),
            "raw response must not be copied into the visible error"
        );
    }

    fn error_payload<const N: usize>(fields: [(&str, Value); N]) -> Value {'''
source = replace_once(
    source,
    http_test_anchor,
    http_test,
    "provider diagnostic regression test"
)
path.write_text(source, encoding="utf-8")

print(
    "Applied OpenRouter reasoning_details round-trip fix, "
    "non-Gemini replay, and bounded HTTP provider diagnostics."
)
