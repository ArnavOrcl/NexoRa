-- Run once in an empty MySQL demo database selected by the operator.

CREATE TABLE client_registry (
    client_no VARCHAR(160) NOT NULL,
    display_label VARCHAR(160) NOT NULL,
    dob_us VARCHAR(32) NOT NULL,
    CONSTRAINT pk_cedar_clients PRIMARY KEY (client_no)
) ENGINE = InnoDB DEFAULT CHARACTER SET = utf8mb4 COLLATE = utf8mb4_bin;

CREATE TABLE deposit_products (
    deposit_no VARCHAR(160) NOT NULL,
    holder_no VARCHAR(160) NOT NULL,
    ledger_balance_minor BIGINT NOT NULL,
    product_key VARCHAR(32) NOT NULL,
    CONSTRAINT pk_cedar_deposits PRIMARY KEY (deposit_no),
    CONSTRAINT fk_cedar_deposit_holder FOREIGN KEY (holder_no) REFERENCES client_registry (client_no)
) ENGINE = InnoDB DEFAULT CHARACTER SET = utf8mb4 COLLATE = utf8mb4_bin;

CREATE TABLE ledger_postings (
    posting_no VARCHAR(160) NOT NULL,
    deposit_no VARCHAR(160) NOT NULL,
    movement_minor BIGINT NOT NULL,
    movement_code VARCHAR(16) NOT NULL,
    CONSTRAINT pk_cedar_postings PRIMARY KEY (posting_no),
    CONSTRAINT fk_cedar_posting_deposit FOREIGN KEY (deposit_no) REFERENCES deposit_products (deposit_no)
) ENGINE = InnoDB DEFAULT CHARACTER SET = utf8mb4 COLLATE = utf8mb4_bin;
