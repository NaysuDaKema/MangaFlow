#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# MangaFlow — первичная настройка свежей VM (Oracle Cloud Always Free).
#
# Запускать ОДИН РАЗ на чистой машине, от пользователя с sudo:
#   curl -fsSL https://raw.githubusercontent.com/<owner>/<repo>/main/deploy/bootstrap-vm.sh | bash
# или, если репозиторий уже склонирован:
#   sudo bash deploy/bootstrap-vm.sh
#
# Идемпотентен: повторный запуск ничего не ломает, только проверяет и дополняет.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/mangaflow}"
REPO_URL="${REPO_URL:-}"
DOMAIN="${DOMAIN:-}"

c_info()  { printf '\033[36m==> %s\033[0m\n' "$1"; }
c_ok()    { printf '\033[32m    %s\033[0m\n' "$1"; }
c_warn()  { printf '\033[33m    %s\033[0m\n' "$1"; }
c_err()   { printf '\033[31m    %s\033[0m\n' "$1" >&2; }

[ "$(id -u)" -eq 0 ] || { c_err "запустите через sudo"; exit 1; }

# ── 1. Docker + compose plugin ───────────────────────────────────────────────
c_info "Docker"
if command -v docker >/dev/null 2>&1; then
  c_ok "docker уже установлен: $(docker --version)"
else
  curl -fsSL https://get.docker.com | sh
  c_ok "docker установлен: $(docker --version)"
fi
if docker compose version >/dev/null 2>&1; then
  c_ok "compose plugin: $(docker compose version --short)"
else
  c_err "нет плагина 'docker compose' (v2). Установите docker-compose-plugin."
  exit 1
fi
systemctl enable --now docker >/dev/null 2>&1 || true

# ── 2. Firewall ──────────────────────────────────────────────────────────────
# ВАЖНО ПРО ORACLE: облачный Security List (в консоли) и локальный iptables —
# это ДВА разных барьера. Даже если в консоли открыть 80/443, образ Oracle
# по умолчанию режет их своим iptables. Открываем оба, иначе TLS не выпустится.
c_info "Firewall"
if command -v iptables >/dev/null 2>&1; then
  for port in 80 443; do
    if ! iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null; then
      iptables -I INPUT -p tcp --dport "$port" -j ACCEPT
      c_ok "iptables: открыт порт $port"
    else
      c_ok "iptables: порт $port уже открыт"
    fi
  done
  # Сохраняем правила, чтобы они пережили перезагрузку.
  if command -v netfilter-persistent >/dev/null 2>&1; then
    netfilter-persistent save >/dev/null 2>&1 && c_ok "правила сохранены (netfilter-persistent)"
  elif [ -d /etc/iptables ]; then
    iptables-save > /etc/iptables/rules.v4 && c_ok "правила сохранены (/etc/iptables/rules.v4)"
  else
    c_warn "не нашёл способа сохранить iptables — проверьте правила после перезагрузки"
  fi
else
  c_warn "iptables не найден — если это Oracle, откройте 80/443 в Security List вручную"
fi

# ── 3. Репозиторий ───────────────────────────────────────────────────────────
c_info "Репозиторий в $APP_DIR"
if [ -d "$APP_DIR/.git" ]; then
  c_ok "уже склонирован, обновляю"
  git -C "$APP_DIR" fetch --all --prune && git -C "$APP_DIR" reset --hard origin/main
else
  [ -n "$REPO_URL" ] || { c_err "каталога $APP_DIR нет и REPO_URL не задан. Пример: REPO_URL=git@github.com:me/mangaflow.git sudo -E bash deploy/bootstrap-vm.sh"; exit 1; }
  mkdir -p "$(dirname "$APP_DIR")"
  git clone "$REPO_URL" "$APP_DIR"
  c_ok "склонирован в $APP_DIR"
fi
cd "$APP_DIR"

# ── 4. deploy/.env ───────────────────────────────────────────────────────────
c_info "Конфигурация deploy/.env"
if [ -f deploy/.env ]; then
  c_ok "уже существует — не трогаю"
else
  cp deploy/.env.example deploy/.env
  # Секрет генерируем сразу, чтобы никто не оставил заглушку.
  secret="$(python3 -c 'import secrets;print(secrets.token_urlsafe(48))' 2>/dev/null || openssl rand -base64 48)"
  pgpass="$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))' 2>/dev/null || openssl rand -base64 24)"
  sed -i "s|^MANGAFLOW_SECRET_KEY=.*|MANGAFLOW_SECRET_KEY=${secret}|" deploy/.env
  sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=${pgpass}|" deploy/.env
  [ -n "$DOMAIN" ] && sed -i "s|^DOMAIN=.*|DOMAIN=${DOMAIN}|" deploy/.env
  chmod 600 deploy/.env
  c_ok "создан deploy/.env (права 600), секреты сгенерированы"
  c_warn "проверьте DOMAIN и ADMIN_EMAIL: nano deploy/.env"
fi

# shellcheck disable=SC1091
set -a; . deploy/.env; set +a
: "${DOMAIN:?DOMAIN не задан в deploy/.env}"

# ── 5. Рендер nginx.conf из шаблона ──────────────────────────────────────────
c_info "nginx.conf для домена $DOMAIN"
if command -v envsubst >/dev/null 2>&1; then
  DOMAIN="$DOMAIN" ADMIN_EMAIL="${ADMIN_EMAIL:-admin@$DOMAIN}" \
    envsubst '${DOMAIN} ${ADMIN_EMAIL}' < deploy/nginx.conf.template > deploy/nginx.conf
  c_ok "deploy/nginx.conf создан из шаблона"
else
  sed "s|\${DOMAIN}|$DOMAIN|g" deploy/nginx.conf.template > deploy/nginx.conf
  c_ok "deploy/nginx.conf создан через sed (envsubst не установлен)"
fi

# ── 6. Первичный выпуск сертификата ──────────────────────────────────────────
c_info "TLS-сертификат Let's Encrypt"
if docker volume ls --format '{{.Name}}' | grep -q certbot-certs; then
  c_ok "том с сертификатами уже есть — пропускаю выпуск"
else
  c_warn "выпускаю сертификат через webroot; домен должен уже указывать на эту машину"
  # Временный HTTP-конфиг: только ACME-челлендж, без ссылок на несуществующий сертификат.
  cat > /tmp/nginx-acme.conf <<EOF
server {
    listen 80;
    server_name ${DOMAIN};
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 200 'mangaflow bootstrap'; }
}
EOF
  mkdir -p /tmp/mangaflow-acme
  cp /tmp/nginx-acme.conf /tmp/mangaflow-acme/default.conf
  docker run -d --name mangaflow-acme -p 80:80 \
    -v /tmp/mangaflow-acme:/etc/nginx/conf.d:ro \
    -v mangaflow-prod_certbot-webroot:/var/www/certbot \
    nginx:1.27-alpine >/dev/null
  sleep 5
  docker run --rm \
    -v mangaflow-prod_certbot-webroot:/var/www/certbot \
    -v mangaflow-prod_certbot-certs:/etc/letsencrypt \
    certbot/certbot certonly --webroot -w /var/www/certbot \
    -d "$DOMAIN" --email "${ADMIN_EMAIL:-admin@$DOMAIN}" --agree-tos --non-interactive \
    && c_ok "сертификат получен" \
    || c_err "сертификат не получен — проверьте A-запись DNS и Security List (порт 80)"
  docker rm -f mangaflow-acme >/dev/null 2>&1 || true
fi

# ── 7. Запуск стека ──────────────────────────────────────────────────────────
c_info "Запуск контейнеров"
docker compose -f docker-compose.prod.yml up -d --remove-orphans

c_info "Ожидание готовности"
for i in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1/api/v1/health" >/dev/null 2>&1; then
    c_ok "backend отвечает"
    break
  fi
  sleep 5
done

docker compose -f docker-compose.prod.yml ps

cat <<EOF

$(c_ok "Готово")

  API:        https://${DOMAIN}/api/v1/health
  OPDS:       https://${DOMAIN}/opds
  Перезапуск: cd ${APP_DIR} && docker compose -f docker-compose.prod.yml restart
  Логи:       cd ${APP_DIR} && docker compose -f docker-compose.prod.yml logs -f backend
  Обновление: придёт само из GitHub Actions (.github/workflows/deploy-backend.yml)

  В приложении укажите адрес бэкенда: https://${DOMAIN}

Обязательно настройте авто-обновление сертификата (cron):
  0 3 * * * cd ${APP_DIR} && docker compose -f docker-compose.prod.yml run --rm certbot renew --quiet && docker compose -f docker-compose.prod.yml exec -T nginx nginx -s reload
EOF
