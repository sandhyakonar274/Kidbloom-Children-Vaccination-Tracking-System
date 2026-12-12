-- KidBloom - Real-World Child Vaccination & Hospital Coordination Platform
-- Reference PostgreSQL/MySQL DDL & Official UIP Schedule Catalog Only
-- NOTE: No hardcoded admin credentials, no fake hospitals, and no fabricated inventory are seeded.
-- Use `flask create-admin` to securely provision the initial administrator account.

CREATE DATABASE IF NOT EXISTS `kidbloom` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE `kidbloom`;

CREATE TABLE IF NOT EXISTS `admin` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(100) NOT NULL DEFAULT 'Platform Administrator',
  `email` VARCHAR(120) NOT NULL UNIQUE,
  `password_hash` VARCHAR(255) NOT NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `vaccines` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(100) NOT NULL,
  `dose` VARCHAR(50) NOT NULL,
  `disease_prevented` VARCHAR(200) NOT NULL,
  `age_group` VARCHAR(50) NOT NULL,
  `age_days` INT NOT NULL DEFAULT 0,
  `is_mandatory` TINYINT(1) DEFAULT 1,
  `govt_cost` FLOAT DEFAULT 0.0,
  `private_cost` FLOAT DEFAULT 500.0,
  `route` VARCHAR(100) DEFAULT 'As per UIP guidelines',
  `schedule_version` VARCHAR(30) DEFAULT 'UIP-India-2026.1',
  `description` TEXT,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Official National UIP (Universal Immunization Programme) Reference Catalog
INSERT INTO `vaccines` (`name`, `dose`, `disease_prevented`, `age_group`, `age_days`, `is_mandatory`, `govt_cost`, `private_cost`, `description`) VALUES
('BCG', '0.1 ml', 'Tuberculosis (TB)', 'Birth', 0, 1, 0.0, 350.0, 'Single dose given at birth or as early as possible.'),
('OPV 0', '2 drops', 'Poliomyelitis (Polio)', 'Birth', 0, 1, 0.0, 150.0, 'Oral polio vaccine dose at birth.'),
('Hepatitis B-1', '0.5 ml', 'Hepatitis B Virus', 'Birth', 0, 1, 0.0, 400.0, 'Given within 24 hours of birth.'),
('Pentavalent 1', '0.5 ml', 'Diphtheria, Pertussis, Tetanus, HepB, Hib', '6 Weeks', 42, 1, 0.0, 850.0, 'First primary combination vaccine dose.'),
('OPV 1', '2 drops', 'Polio', '6 Weeks', 42, 1, 0.0, 150.0, 'First oral polio dose.'),
('Rotavirus 1', '5 drops', 'Rotavirus Diarrhea', '6 Weeks', 42, 1, 0.0, 1200.0, 'Oral drops preventing severe infantile diarrhea.'),
('Pentavalent 2', '0.5 ml', 'Diphtheria, Pertussis, Tetanus, HepB, Hib', '10 Weeks', 70, 1, 0.0, 850.0, 'Second primary combination vaccine dose.'),
('OPV 2', '2 drops', 'Polio', '10 Weeks', 70, 1, 0.0, 150.0, 'Second oral polio dose.'),
('Pentavalent 3', '0.5 ml', 'Diphtheria, Pertussis, Tetanus, HepB, Hib', '14 Weeks', 98, 1, 0.0, 850.0, 'Third primary combination vaccine dose.'),
('OPV 3', '2 drops', 'Polio', '14 Weeks', 98, 1, 0.0, 150.0, 'Third oral polio dose.'),
('IPV 1', '0.1 ml', 'Polio (Inactivated)', '14 Weeks', 98, 1, 0.0, 600.0, 'Injectable polio vaccine dose.'),
('Measles / MR 1', '0.5 ml', 'Measles & Rubella', '9 Months', 270, 1, 0.0, 750.0, 'First MR dose.'),
('JE 1', '0.5 ml', 'Japanese Encephalitis', '9 Months', 270, 0, 0.0, 900.0, 'Given in endemic districts.'),
('Vitamin A (1st Dose)', '1 ml (1 Lakh IU)', 'Vitamin A Deficiency & Night Blindness', '9 Months', 270, 1, 0.0, 50.0, 'Oral Vitamin A syrup.'),
('DPT Booster 1', '0.5 ml', 'Diphtheria, Tetanus, Pertussis', '16-24 Months', 540, 1, 0.0, 650.0, 'First booster dose.'),
('Measles / MR 2', '0.5 ml', 'Measles & Rubella', '16-24 Months', 540, 1, 0.0, 750.0, 'Second MR dose.'),
('OPV Booster', '2 drops', 'Polio', '16-24 Months', 540, 1, 0.0, 150.0, 'Booster oral polio dose.'),
('DPT Booster 2', '0.5 ml', 'Diphtheria, Tetanus, Pertussis', '5 Years', 1825, 1, 0.0, 650.0, 'Second DPT booster dose.');
