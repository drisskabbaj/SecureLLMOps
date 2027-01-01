#!/usr/bin/env bash
# Installs the tools in versions.yml for Linux x86_64 or WSL2 and checks each checksum.
#
# Usage: scripts/install-tools.sh [TOOL...]   INSTALL_DIR defaults to ~/.local/bin
set -euo pipefail
source "$(dirname "$0")/lib.sh"

INSTALL_DIR=${INSTALL_DIR:-$HOME/.local/bin}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

[[ $(uname -s)-$(uname -m) == Linux-x86_64 ]] || die "Only Linux x86_64 is supported"
require curl jq tar unzip xz

url() {
  case $1 in
    kind) echo "https://github.com/kubernetes-sigs/kind/releases/download/v$2/kind-linux-amd64" ;;
    kubectl) echo "https://dl.k8s.io/release/v$2/bin/linux/amd64/kubectl" ;;
    helm) echo "https://get.helm.sh/helm-v$2-linux-amd64.tar.gz" ;;
    terraform) echo "https://releases.hashicorp.com/terraform/$2/terraform_$2_linux_amd64.zip" ;;
    trivy) echo "https://github.com/aquasecurity/trivy/releases/download/v$2/trivy_$2_Linux-64bit.tar.gz" ;;
    shellcheck) echo "https://github.com/koalaman/shellcheck/releases/download/v$2/shellcheck-v$2.linux.x86_64.tar.xz" ;;
  esac
}

mkdir -p "$INSTALL_DIR"
(($# > 0)) || set -- kind kubectl helm terraform trivy shellcheck
for tool in "$@"; do
  read -r version checksum < <(sed 1d versions.yml |
    jq -r --arg tool "$tool" '.tools[$tool] // empty | join(" ")') || die "Unknown tool: $tool"
  link=$(url "$tool" "$version")
  curl -fsSL --retry 3 -o "$work/download" "$link"
  sha256sum --check --quiet <<<"$checksum  $work/download"
  mkdir "$work/$tool"
  case $link in
    *.zip) unzip -q "$work/download" -d "$work/$tool" ;;
    *.tar.*) tar -xf "$work/download" -C "$work/$tool" ;;
    *) mv "$work/download" "$work/$tool/$tool" ;;
  esac
  install -m 0755 "$(find "$work/$tool" -type f -name "$tool")" "$INSTALL_DIR/$tool"
  echo "Installed $tool $version"
done
[[ :$PATH: == *:$INSTALL_DIR:* ]] || echo "Add $INSTALL_DIR to your PATH"
