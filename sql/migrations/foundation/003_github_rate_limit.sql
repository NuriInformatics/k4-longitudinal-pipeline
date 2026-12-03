CREATE TABLE pipeline.github_rate_limit (
    singleton boolean PRIMARY KEY CHECK (singleton),
    retry_at timestamptz NOT NULL
);

INSERT INTO pipeline.github_rate_limit (singleton, retry_at)
VALUES (true, now());
