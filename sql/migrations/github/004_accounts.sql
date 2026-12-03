ALTER TABLE operational.contributors RENAME TO accounts;

ALTER TABLE operational.issues RENAME COLUMN creator_id TO opened_by_account_id;

ALTER TABLE operational.accounts
    ADD COLUMN source_response_id uuid REFERENCES raw.api_responses;

COMMENT ON COLUMN operational.accounts.source_response_id IS
    'Respons asal observasi akun; NULL untuk baris lama tanpa referensi raw';
