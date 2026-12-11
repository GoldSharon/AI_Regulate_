CREATE TABLE rbi__customer_profiles (
    customer_id TEXT PRIMARY KEY NOT NULL,
    email TEXT,
    contact_list TEXT,
    biometric_template BLOB
);
CREATE TABLE sebi__broker_alerts (
    account_ref TEXT PRIMARY KEY NOT NULL,
    email TEXT,
    tax_identifier TEXT,
    campaign_code TEXT
);
CREATE TABLE irdai__claim_intake (
    policy_number TEXT PRIMARY KEY NOT NULL,
    diagnosis_notes TEXT,
    beneficiary_phone TEXT
);
INSERT INTO rbi__customer_profiles(customer_id, email) VALUES ('DEMO-C01', 'onboarding@example.invalid');
INSERT INTO sebi__broker_alerts(account_ref, email) VALUES ('DEMO-B01', 'alerts@example.invalid');
INSERT INTO irdai__claim_intake(policy_number) VALUES ('DEMO-P01');
