#!/usr/bin/env bash
set -e

docker network create beebridge-net >/dev/null 2>&1 || true

# Pull via fast China mirror if not cached locally
if ! docker image inspect mariadb:10.11 >/dev/null 2>&1; then
  if docker pull docker.1ms.run/library/mariadb:10.11; then
    docker tag docker.1ms.run/library/mariadb:10.11 mariadb:10.11
  else
    docker pull docker.m.daocloud.io/library/mariadb:10.11
    docker tag docker.m.daocloud.io/library/mariadb:10.11 mariadb:10.11
  fi
fi

if ! docker image inspect dolibarr/dolibarr:latest >/dev/null 2>&1; then
  if docker image inspect docker.1ms.run/dolibarr/dolibarr:latest >/dev/null 2>&1; then
    docker tag docker.1ms.run/dolibarr/dolibarr:latest dolibarr/dolibarr:latest
  else
    docker pull docker.1ms.run/dolibarr/dolibarr:latest
    docker tag docker.1ms.run/dolibarr/dolibarr:latest dolibarr/dolibarr:latest
  fi
fi

# 1. Redis 7 AOF
if docker inspect beebridge-redis >/dev/null 2>&1; then
  docker start beebridge-redis >/dev/null
  docker network connect beebridge-net beebridge-redis >/dev/null 2>&1 || true
else
  docker run -d --name beebridge-redis --restart unless-stopped --network beebridge-net \
    -p 6379:6379 -v beebridge-redis-data:/data \
    redis:7-alpine redis-server --appendonly yes >/dev/null
fi

# 2. MariaDB 10.11
if docker inspect beebridge-mariadb >/dev/null 2>&1; then
  docker start beebridge-mariadb >/dev/null
else
  docker run -d --name beebridge-mariadb --restart unless-stopped --network beebridge-net \
    -p 33060:3306 -v beebridge-mariadb-data:/var/lib/mysql \
    -e MARIADB_ROOT_PASSWORD=beebridge_root_2026 \
    mariadb:10.11 --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci >/dev/null
fi

echo "[BeeBridge] Waiting for MariaDB..."
for i in $(seq 1 45); do
  if docker exec beebridge-mariadb mariadb-admin ping -h 127.0.0.1 -uroot -pbeebridge_root_2026 --silent >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

docker exec -i beebridge-mariadb mariadb -uroot -pbeebridge_root_2026 -e \
  "CREATE DATABASE IF NOT EXISTS doli_erp CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; \
   CREATE DATABASE IF NOT EXISTS doli_treasury CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; \
   CREATE USER IF NOT EXISTS 'doli'@'%' IDENTIFIED BY 'doli_pass_2026'; \
   GRANT ALL PRIVILEGES ON doli_erp.* TO 'doli'@'%'; \
   GRANT ALL PRIVILEGES ON doli_treasury.* TO 'doli'@'%'; \
   FLUSH PRIVILEGES;"
echo "[BeeBridge] MariaDB ready (doli_erp & doli_treasury)."

# 3. Dolibarr ERP (:8101)
if docker inspect beebridge-dolibarr-erp >/dev/null 2>&1; then
  docker start beebridge-dolibarr-erp >/dev/null
else
  docker run -d --name beebridge-dolibarr-erp --restart unless-stopped --network beebridge-net -p 8101:80 \
    -v beebridge-doli-erp-docs:/var/www/documents \
    -e DOLI_INSTALL_AUTO=1 \
    -e DOLI_PROD=1 \
    -e DOLI_DB_TYPE=mysqli \
    -e DOLI_DB_HOST=beebridge-mariadb \
    -e DOLI_DB_HOST_PORT=3306 \
    -e DOLI_DB_NAME=doli_erp \
    -e DOLI_DB_USER=doli \
    -e DOLI_DB_PASSWORD=doli_pass_2026 \
    -e DOLI_ADMIN_LOGIN=admin \
    -e DOLI_ADMIN_PASSWORD=BeeBridgeAdmin2026 \
    -e DOLI_URL_ROOT=http://127.0.0.1:8101 \
    -e DOLI_COMPANY_NAME=StarSea_ERP \
    -e DOLI_MODULES=modSociete,modFournisseur,modCommande,modFacture \
    -e DOLI_ENABLE_MODULES=Societe,Fournisseur,Commande,Facture \
    -e PHP_INI_DATE_TIMEZONE=Asia/Shanghai \
    dolibarr/dolibarr:latest >/dev/null
fi

# 4. Dolibarr Treasury (:8102)
if docker inspect beebridge-dolibarr-treasury >/dev/null 2>&1; then
  docker start beebridge-dolibarr-treasury >/dev/null
else
  docker run -d --name beebridge-dolibarr-treasury --restart unless-stopped --network beebridge-net -p 8102:80 \
    -v beebridge-doli-treasury-docs:/var/www/documents \
    -e DOLI_INSTALL_AUTO=1 \
    -e DOLI_PROD=1 \
    -e DOLI_DB_TYPE=mysqli \
    -e DOLI_DB_HOST=beebridge-mariadb \
    -e DOLI_DB_HOST_PORT=3306 \
    -e DOLI_DB_NAME=doli_treasury \
    -e DOLI_DB_USER=doli \
    -e DOLI_DB_PASSWORD=doli_pass_2026 \
    -e DOLI_ADMIN_LOGIN=admin \
    -e DOLI_ADMIN_PASSWORD=BeeBridgeAdmin2026 \
    -e DOLI_URL_ROOT=http://127.0.0.1:8102 \
    -e DOLI_COMPANY_NAME=StarSea_Treasury \
    -e DOLI_MODULES=modSociete,modBanque,modFacture \
    -e DOLI_ENABLE_MODULES=Societe,Banque,Facture \
    -e PHP_INI_DATE_TIMEZONE=Asia/Shanghai \
    dolibarr/dolibarr:latest >/dev/null
fi

# 5. Heterogeneous Legacy Expense Portal (:8104)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
if ! curl -fsS http://127.0.0.1:8104/health >/dev/null 2>&1; then
  if docker inspect beebridge-expense-portal >/dev/null 2>&1; then
    docker start beebridge-expense-portal >/dev/null
  else
    PYTHON_BIN="$REPO_DIR/.venv/bin/python"
    [ -x "$PYTHON_BIN" ] || PYTHON_BIN="python3"
    nohup "$PYTHON_BIN" -m apps.legacy_expense_portal.server --host 0.0.0.0 --port 8104 >/tmp/beebridge-expense-portal.log 2>&1 &
  fi
  for i in $(seq 1 15); do
    if curl -fsS http://127.0.0.1:8104/health >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
fi
echo "[BeeBridge] Legacy Expense Portal target listening at http://127.0.0.1:8104"

docker ps --format "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"
