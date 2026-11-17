#!/bin/bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$PROJECT_DIR/build/swift-cache"
/usr/bin/swiftc "$PROJECT_DIR/auth_helper/TrustCertificate.swift" -o "$PROJECT_DIR/assets/trust_certificate" -framework Security -module-cache-path "$PROJECT_DIR/build/swift-cache"
