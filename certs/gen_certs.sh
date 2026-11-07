#!/usr/bin/env bash
# Gera uma CA de teste e um certificado de servidor (SAN: localhost e 127.0.0.1).
# Uso: certs/gen_certs.sh [diretório-de-saída] [--force]
# Somente para testes: as chaves privadas nunca devem ser versionadas (veja certs/.gitignore).
set -euo pipefail

# No Git Bash (Windows), sem isso "/CN=..." seria convertido em um caminho de arquivo.
export MSYS_NO_PATHCONV=1

# "pwd -W" gives a C:/... path that the native Windows openssl understands; plain "pwd" elsewhere.
abs_path() { (cd "$1" && { pwd -W 2>/dev/null || pwd; }); }

OUT="$(abs_path "$(dirname "$0")")"
FORCE=0
for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    *) mkdir -p "$arg"; OUT="$(abs_path "$arg")" ;;
  esac
done

if [[ -f "$OUT/ca.pem" && $FORCE -eq 0 ]]; then
  echo "Os certificados já existem em $OUT (use --force para recriá-los)."
  exit 0
fi

DAYS=825
WORK="$OUT/.work"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT

echo "==> CA de teste"
openssl genrsa -out "$OUT/ca.key" 2048 2>/dev/null
openssl req -x509 -new -key "$OUT/ca.key" -sha256 -days "$DAYS" \
  -subj "/CN=Chatly Test CA" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -out "$OUT/ca.pem"

echo "==> Certificado do servidor (SAN: localhost, 127.0.0.1)"
openssl genrsa -out "$OUT/server.key" 2048 2>/dev/null
openssl req -new -key "$OUT/server.key" -subj "/CN=localhost" -out "$WORK/server.csr"
cat > "$WORK/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:localhost,IP:127.0.0.1
EOF
openssl x509 -req -in "$WORK/server.csr" -CA "$OUT/ca.pem" -CAkey "$OUT/ca.key" -CAcreateserial \
  -CAserial "$WORK/ca.srl" -sha256 -days "$DAYS" -extfile "$WORK/server.ext" -out "$OUT/server.pem" 2>/dev/null

echo "==> Verificação"
openssl verify -CAfile "$OUT/ca.pem" "$OUT/server.pem"
openssl x509 -in "$OUT/server.pem" -noout -subject -ext subjectAltName
echo "Arquivos gerados em $OUT: ca.pem, ca.key, server.pem, server.key"
