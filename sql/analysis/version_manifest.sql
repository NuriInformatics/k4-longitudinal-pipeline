SELECT DISTINCT ON (lower(input_manifest->>'repository'))
    id AS dataset_version_id, study_id, transform_version, built_at,
    input_manifest->>'repository' AS repo,
    input_manifest->>'tip_sha' AS tip_sha,
    input_manifest->>'source_scope_version' AS source_scope_version,
    input_manifest->>'analysis_config_sha256' AS analysis_config_sha256,
    input_manifest #>> '{issue_input,bug_label_rule,sha256}' AS label_rule_sha256
FROM analytics.dataset_versions
WHERE study_id = :'study_id'::uuid
  AND transform_version = :'transform_version'
  AND built_at <= :'as_of'::timestamptz
ORDER BY lower(input_manifest->>'repository'), built_at DESC, id DESC;
