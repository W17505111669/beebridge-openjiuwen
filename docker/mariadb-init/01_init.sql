-- BeeBridge 4.0 MariaDB 10.11 fresh-volume initialization
CREATE DATABASE IF NOT EXISTS doli_erp CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS doli_treasury CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'doli'@'%' IDENTIFIED BY 'doli_pass_2026';
CREATE USER IF NOT EXISTS 'doli'@'localhost' IDENTIFIED BY 'doli_pass_2026';

GRANT ALL PRIVILEGES ON doli_erp.* TO 'doli'@'%';
GRANT ALL PRIVILEGES ON doli_treasury.* TO 'doli'@'%';
GRANT ALL PRIVILEGES ON doli_erp.* TO 'doli'@'localhost';
GRANT ALL PRIVILEGES ON doli_treasury.* TO 'doli'@'localhost';

FLUSH PRIVILEGES;
