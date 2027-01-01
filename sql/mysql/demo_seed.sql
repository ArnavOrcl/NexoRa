-- One-time seed for an empty demo schema. Use a client that stops on errors.

START TRANSACTION;

INSERT INTO legacy_customers (id, name, date_of_birth) VALUES
    ('C001', 'Demo Customer One', '12/05/1995'),
    ('C002', 'Demo Customer Two', '23/11/1988');

INSERT INTO legacy_accounts (id, customer_id, balance_paise, type_code) VALUES
    ('A001', 'C001', 100000, 'SAV'),
    ('A002', 'C002', 250000, 'CUR');

INSERT INTO legacy_transactions (id, account_id, amount_rupees, direction) VALUES
    ('T001', 'A001', 300, 'DEBIT'),
    ('T002', 'A002', 500, 'CREDIT');

COMMIT;
