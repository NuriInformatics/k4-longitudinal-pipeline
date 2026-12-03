CREATE TABLE operational.git_identities (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    git_name text NOT NULL,
    git_email text NOT NULL,
    account_id bigint REFERENCES operational.accounts,
    mapping_status text NOT NULL DEFAULT 'unresolved' CHECK (
        mapping_status IN ('verified', 'unresolved', 'ambiguous')
    ),
    UNIQUE (git_name, git_email),
    CHECK ((mapping_status = 'verified') = (account_id IS NOT NULL))
);

CREATE TABLE operational.commits (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES operational.repositories,
    sha text NOT NULL CHECK (sha ~ '^[0-9a-f]{40}$'),
    author_identity_id bigint REFERENCES operational.git_identities,
    committer_identity_id bigint REFERENCES operational.git_identities,
    authored_at timestamptz NOT NULL,
    committed_at timestamptz NOT NULL,
    message text NOT NULL,
    observed_at timestamptz NOT NULL,
    UNIQUE (repository_id, sha),
    UNIQUE (id, repository_id)
);

CREATE TABLE operational.commit_parents (
    commit_id bigint NOT NULL REFERENCES operational.commits,
    parent_order integer NOT NULL CHECK (parent_order > 0),
    parent_sha text NOT NULL CHECK (parent_sha ~ '^[0-9a-f]{40}$'),
    PRIMARY KEY (commit_id, parent_order)
);

CREATE TABLE operational.git_history_scans (
    id uuid PRIMARY KEY,
    study_id uuid NOT NULL REFERENCES analytics.studies,
    repository_id bigint NOT NULL REFERENCES operational.repositories,
    ref text NOT NULL,
    tip_sha text NOT NULL CHECK (tip_sha ~ '^[0-9a-f]{40}$'),
    observed_at timestamptz NOT NULL,
    UNIQUE (study_id, repository_id, ref, tip_sha),
    UNIQUE (id, repository_id)
);

CREATE TABLE operational.git_history_scan_commits (
    scan_id uuid NOT NULL,
    repository_id bigint NOT NULL,
    commit_id bigint NOT NULL,
    PRIMARY KEY (scan_id, commit_id),
    FOREIGN KEY (scan_id, repository_id) REFERENCES operational.git_history_scans (id, repository_id),
    FOREIGN KEY (commit_id, repository_id) REFERENCES operational.commits (id, repository_id)
);

CREATE INDEX commits_by_repository_date ON operational.commits (repository_id, committed_at);
