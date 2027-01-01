-- Run once in an empty Oracle demo schema selected by the operator.

CREATE TABLE stage_runs (
    run_id VARCHAR2(32 CHAR) NOT NULL,
    last_updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT pk_stage_runs PRIMARY KEY (run_id)
);

CREATE TABLE stage_customers (
    run_id VARCHAR2(32 CHAR) NOT NULL,
    id VARCHAR2(160 CHAR) NOT NULL,
    name VARCHAR2(160 CHAR) NOT NULL,
    date_of_birth DATE NOT NULL,
    last_updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT pk_stage_customers PRIMARY KEY (run_id, id),
    CONSTRAINT fk_stage_customer_run FOREIGN KEY (run_id) REFERENCES stage_runs (run_id)
);

CREATE TABLE stage_accounts (
    run_id VARCHAR2(32 CHAR) NOT NULL,
    id VARCHAR2(160 CHAR) NOT NULL,
    customer_id VARCHAR2(160 CHAR) NOT NULL,
    balance_paise NUMBER(19, 0) NOT NULL,
    account_type VARCHAR2(160 CHAR) NOT NULL,
    last_updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT pk_stage_accounts PRIMARY KEY (run_id, id),
    CONSTRAINT fk_stage_account_customer FOREIGN KEY (run_id, customer_id) REFERENCES stage_customers (run_id, id),
    CONSTRAINT ck_stage_account_type CHECK (TRIM(account_type) IS NOT NULL),
    CONSTRAINT ck_stage_balance_range CHECK (balance_paise BETWEEN -9223372036854775808 AND 9223372036854775807)
);

CREATE TABLE stage_transactions (
    run_id VARCHAR2(32 CHAR) NOT NULL,
    id VARCHAR2(160 CHAR) NOT NULL,
    account_id VARCHAR2(160 CHAR) NOT NULL,
    amount_paise NUMBER(19, 0) NOT NULL,
    last_updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT pk_stage_transactions PRIMARY KEY (run_id, id),
    CONSTRAINT fk_stage_txn_account FOREIGN KEY (run_id, account_id) REFERENCES stage_accounts (run_id, id),
    CONSTRAINT ck_stage_amount_range CHECK (amount_paise BETWEEN -9223372036854775808 AND 9223372036854775807)
);

CREATE TABLE stage_run_reports (
    run_id VARCHAR2(32 CHAR) NOT NULL,
    archived_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    last_updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    report_json CLOB NOT NULL,
    CONSTRAINT pk_stage_run_reports PRIMARY KEY (run_id),
    CONSTRAINT fk_stage_report_run FOREIGN KEY (run_id) REFERENCES stage_runs (run_id)
);

CREATE TABLE stage_owner_corrections (
    run_id VARCHAR2(32 CHAR) NOT NULL,
    applied_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    last_updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    report_json CLOB NOT NULL,
    CONSTRAINT pk_stage_owner_corrections PRIMARY KEY (run_id),
    CONSTRAINT fk_stage_owner_corr_run FOREIGN KEY (run_id) REFERENCES stage_runs (run_id)
);
