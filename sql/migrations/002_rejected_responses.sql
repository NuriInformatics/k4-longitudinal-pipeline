ALTER TABLE raw.api_responses
    DROP CONSTRAINT api_responses_processing_status_check,
    ADD CONSTRAINT api_responses_processing_status_check
        CHECK (processing_status IN ('pending', 'processed', 'http_error', 'rejected'));
