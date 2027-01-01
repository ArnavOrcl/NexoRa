-- Fictional rows. Run once after cedar_schema.sql, using a client that stops on errors.

START TRANSACTION;

INSERT INTO client_registry (client_no, display_label, dob_us) VALUES
    ('CL-301', 'Cedar Sample One', '07/21/1991'),
    ('CL-302', 'Cedar Sample Two', '10/09/1987');

INSERT INTO deposit_products (deposit_no, holder_no, ledger_balance_minor, product_key) VALUES
    ('DP-501', 'CL-301', 145000, 'RET'),
    ('DP-502', 'CL-302', 385000, 'BIZ');

INSERT INTO ledger_postings (posting_no, deposit_no, movement_minor, movement_code) VALUES
    ('LP-701', 'DP-501', 425, 'OUT'),
    ('LP-702', 'DP-501', 18000, 'IN'),
    ('LP-703', 'DP-502', 2750, 'OUT');

COMMIT;
