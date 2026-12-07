#!/usr/bin/env bash
set -euo pipefail
umask 077
# AOSP intentionally publishes this TEST key pair. It is not a release identity.
# Fetch it only in validation jobs; never upload the keystore or use it for release.
revision=045a3d6a3e359633a14853a5a5e1e4f2a11cbdae
base="https://raw.githubusercontent.com/aosp-mirror/platform_build/$revision/target/product/security"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
curl -fsSL --retry 3 "$base/testkey.pk8" -o "$work/testkey.pk8"
curl -fsSL --retry 3 "$base/testkey.x509.pem" -o "$work/testkey.x509.pem"
(
  cd "$work"
  printf '%s\n' '495675d32e89a149d5abe191f4e9c0e218b9068714e9b53a7c91e164a0741a23  testkey.pk8' 'a4384ba815b9499a5ce349b4e33c1755278873fe2eac150a068823f526e6dbde  testkey.x509.pem' | sha256sum -c -
)
password=public-validation-only
mkdir -p signing/package
openssl pkcs8 -inform DER -in "$work/testkey.pk8" -nocrypt -out "$work/testkey.pem"
openssl pkcs12 -export -inkey "$work/testkey.pem" -in "$work/testkey.x509.pem" -name validation -passout "pass:$password" -out signing/package/package.p12
keytool -importkeystore -noprompt -srckeystore signing/package/package.p12 -srcstoretype PKCS12 -srcstorepass "$password" -srcalias validation -destkeystore signing/package/package.keystore -deststoretype BKS -deststorepass "$password" -destkeypass "$password" -destalias validation -providerclass org.bouncycastle.jce.provider.BouncyCastleProvider -providerpath "$(scripts/ensure-bcprov.sh)"
