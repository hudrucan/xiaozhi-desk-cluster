#!/usr/bin/env bash
set -euo pipefail
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
root=${1:?Controller build root required}
target=aarch64-unknown-linux-musl
key=$(cd "$source_dir" && sha256sum build-arm64.sh Cargo.{toml,lock} src/bin/*.rs src/lan_observe.rs | sha256sum)
artifact="$root/desk-node-agents-build/${key%% *}"
mkdir -p "$artifact"
exec 9>"$artifact/.lock"
flock 9
if [[ ! -x "$artifact/desk-peer-arp" || ! -x "$artifact/desk-wifi-watch" ]]; then
    host=$(rustc -vV | awk '/^host:/{print $2}')
    linker="$(rustc --print sysroot)/lib/rustlib/$host/bin/rust-lld"
    [[ -x "$linker" ]]
    export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_LINKER="$linker"
    export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_RUSTFLAGS="-C linker-flavor=ld.lld"
    export CARGO_TARGET_DIR="$artifact/target"
    cargo build --release --locked --target "$target" --manifest-path "$source_dir/Cargo.toml" >&2
    for binary in desk-peer-arp desk-wifi-watch; do
        install -m 0755 "$CARGO_TARGET_DIR/$target/release/$binary" "$artifact/$binary.new"
        mv -f -- "$artifact/$binary.new" "$artifact/$binary"
    done
fi
printf '%s\n' "$artifact"
