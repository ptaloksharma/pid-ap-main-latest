# tests/test_process_invoice.py
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError


def test_process_invoice_returns_queue_and_invoice_ids():
    with patch("ingestion.watcher.get_conn", return_value=MagicMock()), \
         patch("ingestion.watcher.write_audit"), \
         patch("ingestion.watcher._enqueue", return_value=42), \
         patch("ingestion.watcher.download_from_s3"), \
         patch("ingestion.watcher.move_s3_object"), \
         patch("ingestion.watcher.delete_sqs_message"), \
         patch("agents.extraction_agent.run_extraction", return_value=99):
        from ingestion.watcher import process_invoice
        result = process_invoice("inbox/invoice.pdf", "receipt-handle-123")

    assert result == {"queue_id": 42, "invoice_id": 99}


def test_process_invoice_reuses_existing_queue_id_instead_of_double_enqueueing():
    """
    Upload endpoints (api/main.py, api/vendor.py) insert their own
    ingestion_queue row and pass its id through in the SQS message body.
    When process_invoice() receives that queue_id, it must reuse it instead
    of calling _enqueue() to create a second, orphaned row.
    """
    with patch("ingestion.watcher.get_conn", return_value=MagicMock()), \
         patch("ingestion.watcher.write_audit"), \
         patch("ingestion.watcher._enqueue") as mock_enqueue, \
         patch("ingestion.watcher.download_from_s3"), \
         patch("ingestion.watcher.move_s3_object"), \
         patch("ingestion.watcher.delete_sqs_message"), \
         patch("agents.extraction_agent.run_extraction", return_value=99):
        from ingestion.watcher import process_invoice
        result = process_invoice("inbox/invoice.pdf", "receipt-handle-123", queue_id=17)

    assert result == {"queue_id": 17, "invoice_id": 99}
    mock_enqueue.assert_not_called()


def test_process_invoice_marks_queue_failed_on_error():
    with patch("ingestion.watcher.get_conn", return_value=MagicMock()), \
         patch("ingestion.watcher.write_audit"), \
         patch("ingestion.watcher._enqueue", return_value=7), \
         patch("ingestion.watcher.download_from_s3"), \
         patch("ingestion.watcher.move_s3_object"), \
         patch("ingestion.watcher._mark_queue_failed") as mock_fail, \
         patch("ingestion.watcher.delete_sqs_message"), \
         patch("agents.extraction_agent.run_extraction", side_effect=RuntimeError("boom")):
        from ingestion.watcher import process_invoice
        with pytest.raises(RuntimeError, match="boom"):
            process_invoice("inbox/bad.pdf", "receipt-handle-456")

    mock_fail.assert_called_once()
    call_args = mock_fail.call_args[0]
    assert call_args[1] == 7       # queue_id
    assert "boom" in call_args[2]  # reason contains the error message


def _missing_key_error():
    return ClientError(
        {"Error": {"Code": "404", "Message": "Not Found"}},
        "HeadObject",
    )


def test_process_invoice_handles_missing_s3_object_gracefully():
    with patch("ingestion.watcher.get_conn", return_value=MagicMock()), \
         patch("ingestion.watcher.write_audit"), \
         patch("ingestion.watcher._enqueue", return_value=13), \
         patch("ingestion.watcher.download_from_s3", side_effect=_missing_key_error()), \
         patch("ingestion.watcher.move_s3_object") as mock_move, \
         patch("ingestion.watcher._mark_queue_failed") as mock_fail, \
         patch("ingestion.watcher.delete_sqs_message") as mock_delete, \
         patch("ingestion.watcher.SQS_QUEUE_URL", "http://localstack:4566/000000000000/test-queue"):
        from ingestion.watcher import process_invoice
        result = process_invoice("inbox/gone.pdf", "receipt-handle-789")

    # Returns gracefully — does not raise — and reports the outcome distinctly
    # from a normal success (invoice_id is None, status flags what happened).
    assert result == {"queue_id": 13, "invoice_id": None, "status": "missing_source_file"}

    # Queue row marked failed, but no attempt to move a file that never existed.
    mock_fail.assert_called_once()
    assert mock_fail.call_args[0][1] == 13
    mock_move.assert_not_called()

    # Stale message acknowledged so it doesn't loop forever on redelivery.
    mock_delete.assert_called_once()


def test_process_invoice_reraises_non_404_s3_errors():
    other_error = ClientError(
        {"Error": {"Code": "403", "Message": "Forbidden"}},
        "HeadObject",
    )
    with patch("ingestion.watcher.get_conn", return_value=MagicMock()), \
         patch("ingestion.watcher.write_audit"), \
         patch("ingestion.watcher._enqueue", return_value=21), \
         patch("ingestion.watcher.download_from_s3", side_effect=other_error), \
         patch("ingestion.watcher.move_s3_object"), \
         patch("ingestion.watcher._mark_queue_failed") as mock_fail, \
         patch("ingestion.watcher.delete_sqs_message"):
        from ingestion.watcher import process_invoice
        with pytest.raises(ClientError):
            process_invoice("inbox/forbidden.pdf", "receipt-handle-000")

    mock_fail.assert_called_once()
    assert mock_fail.call_args[0][1] == 21
