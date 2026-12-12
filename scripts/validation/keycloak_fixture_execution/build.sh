#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd "$(dirname "$0")" && pwd)"
output="$(realpath -m "${1:?Output JAR path is required}")"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/deps" "$work/classes" "$(dirname "$output")"
maven=https://repo.maven.apache.org/maven2
for artifact in keycloak-core keycloak-server-spi keycloak-server-spi-private keycloak-model-jpa keycloak-services; do
    curl -fsS --retry 3 --max-time 60 \
        "$maven/org/keycloak/$artifact/26.8.2/$artifact-26.8.2.jar" -o "$work/deps/$artifact.jar"
done
curl -fsS --retry 3 --max-time 60 \
    "$maven/jakarta/ws/rs/jakarta.ws.rs-api/3.1.0/jakarta.ws.rs-api-3.1.0.jar" -o "$work/deps/jaxrs.jar"
curl -fsS --retry 3 --max-time 60 \
    "$maven/jakarta/persistence/jakarta.persistence-api/3.1.0/jakarta.persistence-api-3.1.0.jar" -o "$work/deps/jpa.jar"
javac --release 21 -cp "$work/deps/*" -d "$work/classes" "$source_dir/FixtureExecutionFactory.java"
cp -a "$source_dir/META-INF" "$work/classes/"
jar --create --file "$output" -C "$work/classes" .
