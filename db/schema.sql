-- AP Studio Database Schema
-- Run via db/migrate.py

-- Users
CREATE TABLE IF NOT EXISTS users (
    id          SERIAL PRIMARY KEY,
    email       VARCHAR(255) UNIQUE NOT NULL,
    role        VARCHAR(50) NOT NULL CHECK (role IN ('clerk', 'ap_manager', 'admin')),
    full_name   VARCHAR(255),
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Vendors
CREATE TABLE IF NOT EXISTS vendors (
    id              SERIAL PRIMARY KEY,
    name            VARCHAR(255) NOT NULL,
    tax_id          VARCHAR(100),
    email           VARCHAR(255),
    phone           VARCHAR(50),
    address         TEXT,
    payment_terms   INTEGER DEFAULT 30,  -- days
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Vendor portal users (contacts at each vendor who can log in and submit invoices)
CREATE TABLE IF NOT EXISTS vendor_users (
    id            SERIAL PRIMARY KEY,
    vendor_id     INTEGER NOT NULL REFERENCES vendors(id),
    email         VARCHAR(255) NOT NULL,
    full_name     VARCHAR(255),
    password_hash VARCHAR(255),
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Purchase Orders
CREATE TABLE IF NOT EXISTS purchase_orders (
    id              SERIAL PRIMARY KEY,
    po_number       VARCHAR(100) UNIQUE NOT NULL,
    vendor_id       INTEGER NOT NULL REFERENCES vendors(id),
    issued_by       INTEGER REFERENCES users(id),
    status          VARCHAR(50) NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'partially_received', 'received', 'closed', 'cancelled')),
    total_amount    NUMERIC(14, 2) NOT NULL,
    currency        CHAR(3) NOT NULL DEFAULT 'USD',
    issue_date      DATE NOT NULL,
    expiry_date     DATE,
    notes           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Purchase Order Line Items
CREATE TABLE IF NOT EXISTS po_line_items (
    id              SERIAL PRIMARY KEY,
    po_id           INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    line_number     INTEGER NOT NULL,
    description     TEXT NOT NULL,
    quantity        NUMERIC(12, 4) NOT NULL,
    unit_price      NUMERIC(14, 2) NOT NULL,
    total_price     NUMERIC(14, 2) GENERATED ALWAYS AS (quantity * unit_price) STORED,
    unit_of_measure VARCHAR(50),
    UNIQUE (po_id, line_number)
);

-- Goods Receipts
CREATE TABLE IF NOT EXISTS goods_receipts (
    id              SERIAL PRIMARY KEY,
    gr_number       VARCHAR(100) UNIQUE NOT NULL,
    po_id           INTEGER NOT NULL REFERENCES purchase_orders(id),
    received_by     INTEGER REFERENCES users(id),
    received_date   DATE NOT NULL,
    notes           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Goods Receipt Line Items
CREATE TABLE IF NOT EXISTS goods_receipt_items (
    id              SERIAL PRIMARY KEY,
    gr_id           INTEGER NOT NULL REFERENCES goods_receipts(id) ON DELETE CASCADE,
    po_line_item_id INTEGER REFERENCES po_line_items(id),
    description     TEXT,
    quantity_received NUMERIC(12, 4) NOT NULL,
    unit_of_measure VARCHAR(50),
    UNIQUE (gr_id, po_line_item_id)
);

-- Invoices
CREATE TABLE IF NOT EXISTS invoices (
    id                  SERIAL PRIMARY KEY,
    invoice_number      VARCHAR(100) UNIQUE NOT NULL,
    vendor_id           INTEGER REFERENCES vendors(id),
    po_id               INTEGER REFERENCES purchase_orders(id),
    file_path           TEXT,                        -- path to original file on disk
    extracted_data      JSONB,                       -- raw extraction output
    extraction_model    VARCHAR(50),                 -- 'azure' or 'claude'
    total_amount        NUMERIC(14, 2),
    currency            CHAR(3) DEFAULT 'USD',
    invoice_date        DATE,
    due_date            DATE,
    submitted_by        INTEGER REFERENCES users(id),
    vendor_user_id      INTEGER REFERENCES vendor_users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Invoice Line Items
CREATE TABLE IF NOT EXISTS invoice_line_items (
    id              SERIAL PRIMARY KEY,
    invoice_id      INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    line_number     INTEGER NOT NULL,
    description     TEXT,
    quantity        NUMERIC(12, 4),
    unit_price      NUMERIC(14, 2),
    total_price     NUMERIC(14, 2),
    po_line_item_id INTEGER REFERENCES po_line_items(id),
    UNIQUE (invoice_id, line_number)
);

-- Invoice Status (state machine per invoice)
CREATE TABLE IF NOT EXISTS invoice_status (
    id              SERIAL PRIMARY KEY,
    invoice_id      INTEGER NOT NULL UNIQUE REFERENCES invoices(id) ON DELETE CASCADE,
    status          VARCHAR(50) NOT NULL
                        CHECK (status IN (
                            'ingested', 'extracting', 'extracted', 'extraction_failed',
                            'validating', 'validated', 'validation_failed',
                            'pending_approval', 'approved', 'rejected', 'paid',
                            'flagged', 'escalated', 'query_raised'
                        )),
    changed_by      INTEGER REFERENCES users(id),
    validation_result JSONB,                         -- stores match results and discrepancies
    confidence_score  NUMERIC(5,2),
    rationale         TEXT,
    notes           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Ingestion Queue — staging layer for every incoming document.
-- The validation agent promotes clean, unique documents to `invoices`.
-- Duplicates and other rejects remain here and never reach `invoices`.
CREATE TABLE IF NOT EXISTS ingestion_queue (
    id                  BIGSERIAL PRIMARY KEY,
    file_name           VARCHAR(500),
    file_path           TEXT,
    received_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    extracted_data      JSONB,
    extraction_model    VARCHAR(50),
    status              VARCHAR(50) NOT NULL DEFAULT 'pending'
                            CHECK (status IN (
                                'pending', 'extracting', 'extracted',
                                'promoted',               -- moved into invoices
                                'rejected_duplicate',     -- invoice_number already exists
                                'rejected_no_po',         -- no matching PO found
                                'rejected_validation',    -- failed 3-way match
                                'failed_extraction'       -- model could not parse document
                            )),
    promoted_invoice_id INTEGER REFERENCES invoices(id) ON DELETE SET NULL,  -- set when status = 'promoted'
    rejection_reason    TEXT,
    processed_at        TIMESTAMPTZ
);

-- Audit Log (every agent action must write here)
CREATE TABLE IF NOT EXISTS audit_log (
    id          BIGSERIAL PRIMARY KEY,
    event_time  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    agent       VARCHAR(100) NOT NULL,               -- 'ingestion_agent', 'extraction_agent', etc.
    action      VARCHAR(255) NOT NULL,               -- 'file_detected', 'extraction_started', etc.
    entity_type VARCHAR(100),                        -- 'invoice', 'po', 'vendor', etc.
    entity_id   INTEGER,
    actor_id    INTEGER REFERENCES users(id),        -- human actor if applicable
    payload     JSONB,                               -- any relevant data snapshot
    status      VARCHAR(50) DEFAULT 'ok'
                    CHECK (status IN ('ok', 'error', 'warning')),
    error_message TEXT
);

-- Indexes for common query patterns
CREATE INDEX IF NOT EXISTS idx_invoice_status_invoice_id ON invoice_status(invoice_id);
CREATE INDEX IF NOT EXISTS idx_invoice_status_status     ON invoice_status(status);
CREATE INDEX IF NOT EXISTS idx_audit_log_event_time      ON audit_log(event_time DESC);
CREATE INDEX IF NOT EXISTS idx_audit_log_entity          ON audit_log(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_agent           ON audit_log(agent);
CREATE INDEX IF NOT EXISTS idx_invoices_vendor           ON invoices(vendor_id);
CREATE INDEX IF NOT EXISTS idx_invoices_po               ON invoices(po_id);
CREATE INDEX IF NOT EXISTS idx_po_line_items_po          ON po_line_items(po_id);
CREATE INDEX IF NOT EXISTS idx_gr_items_gr               ON goods_receipt_items(gr_id);
CREATE INDEX IF NOT EXISTS idx_ingestion_queue_status    ON ingestion_queue(status);
CREATE INDEX IF NOT EXISTS idx_ingestion_queue_received  ON ingestion_queue(received_at DESC);
CREATE INDEX IF NOT EXISTS idx_vendor_users_vendor       ON vendor_users(vendor_id);
