CREATE TABLE operational.labels (
    id bigint PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES operational.repositories,
    current_name text NOT NULL,
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    UNIQUE (id, repository_id)
);

CREATE INDEX labels_repository_name ON operational.labels (repository_id, current_name);

ALTER TABLE operational.issues
    ADD CONSTRAINT issues_id_repository_unique UNIQUE (id, repository_id);

CREATE TABLE operational.issue_labels (
    issue_id bigint NOT NULL,
    label_id bigint NOT NULL,
    repository_id bigint NOT NULL,
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    PRIMARY KEY (issue_id, label_id),
    FOREIGN KEY (issue_id, repository_id)
        REFERENCES operational.issues (id, repository_id),
    FOREIGN KEY (label_id, repository_id)
        REFERENCES operational.labels (id, repository_id)
);

CREATE INDEX issue_labels_label ON operational.issue_labels (label_id, issue_id);

WITH observed AS MATERIALIZED (
    SELECT
        issue.id AS issue_id,
        CASE
            WHEN jsonb_typeof(label -> 'id') = 'number'
            THEN CASE
                WHEN label ->> 'id' ~ '^[1-9][0-9]{0,18}$'
                    AND (label ->> 'id')::numeric <= 9223372036854775807
                THEN (label ->> 'id')::bigint
            END
        END AS label_id,
        issue.repository_id,
        label ->> 'name' AS name,
        issue.observed_at,
        issue.source_response_id
    FROM operational.issues AS issue
    CROSS JOIN LATERAL jsonb_array_elements(
        CASE jsonb_typeof(issue.labels)
            WHEN 'array' THEN issue.labels
            ELSE '[]'::jsonb
        END
    ) AS label
    WHERE jsonb_typeof(label -> 'name') = 'string'
      AND length(btrim(label ->> 'name')) > 0
), inserted AS (
    INSERT INTO operational.labels (
        id, repository_id, current_name, observed_at, source_response_id
    )
    SELECT DISTINCT ON (label_id)
        label_id, repository_id, name, observed_at, source_response_id
    FROM observed
    WHERE label_id IS NOT NULL
    ORDER BY label_id, observed_at DESC, source_response_id DESC, issue_id, name
    RETURNING id
)
INSERT INTO operational.issue_labels (
    issue_id, label_id, repository_id, observed_at, source_response_id
)
SELECT DISTINCT
    observed.issue_id, observed.label_id, observed.repository_id,
    observed.observed_at, observed.source_response_id
FROM observed
JOIN inserted ON inserted.id = observed.label_id;
