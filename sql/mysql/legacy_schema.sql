-- Run once in an empty MySQL demo database selected by the operator.

CREATE TABLE legacy_customers (
    id VARCHAR(160) NOT NULL,
    name VARCHAR(160) NOT NULL,
    date_of_birth VARCHAR(32) NOT NULL,
    CONSTRAINT pk_legacy_customers PRIMARY KEY (id)
) ENGINE = InnoDB DEFAULT CHARACTER SET = utf8mb4 COLLATE = utf8mb4_bin;

CREATE TABLE legacy_accounts (
    id VARCHAR(160) NOT NULL,
    customer_id VARCHAR(160) NOT NULL,
    balance_paise BIGINT NOT NULL,
    type_code VARCHAR(32) NOT NULL,
    CONSTRAINT pk_legacy_accounts PRIMARY KEY (id),
    CONSTRAINT fk_legacy_account_customer FOREIGN KEY (customer_id) REFERENCES legacy_customers (id)
) ENGINE = InnoDB DEFAULT CHARACTER SET = utf8mb4 COLLATE = utf8mb4_bin;

CREATE TABLE legacy_transactions (
    id VARCHAR(160) NOT NULL,
    account_id VARCHAR(160) NOT NULL,
    amount_rupees BIGINT NOT NULL,
    direction VARCHAR(16) NOT NULL,
    CONSTRAINT pk_legacy_transactions PRIMARY KEY (id),
    CONSTRAINT fk_legacy_transaction_account FOREIGN KEY (account_id) REFERENCES legacy_accounts (id)
) ENGINE = InnoDB DEFAULT CHARACTER SET = utf8mb4 COLLATE = utf8mb4_bin;
