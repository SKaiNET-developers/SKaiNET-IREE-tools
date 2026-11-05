# skainet/iree-linux-arm64 — IREE runtime (cross-)build environment for glibc Linux AArch64.
# The native counterpart of the iree-base-runtime Python wheel: builds iree-run-module,
# iree-benchmark-module, a flat headers+static-libs SDK and the upstream license set for
# Linux ARM64 boards (e.g. Ubuntu 24.04 SBCs), with no Python required on the target.
#
# Vendor-layer contract (docs/VENDOR_LAYERS.md): /iree source tree at v${IREE_VERSION}
# with runtime submodules initialized, cache mount points /iree/build-host and
# /iree/build-linux-arm64.
#
# Build via `make linux-arm64` in the repo root (versions.env is authoritative).
# On an arm64 Docker host the build is native; on amd64 it cross-compiles with the
# distro aarch64-linux-gnu GNU toolchain. Both produce aarch64 glibc binaries.
FROM ubuntu:24.04

ARG IREE_VERSION
# Git ref to clone; defaults to v${IREE_VERSION}. Candidates are tagged iree-<ver> (see versions.env).
ARG IREE_GIT_REF=
RUN test -n "${IREE_VERSION}" \
 || { echo "IREE_VERSION build-arg required (use make)"; exit 1; }

LABEL org.opencontainers.image.title="skainet/iree-linux-arm64" \
      org.opencontainers.image.description="IREE runtime source tree + Linux AArch64 (cross-)build env (SKaiNET-iree-toolchain)" \
      org.opencontainers.image.source="https://github.com/SKaiNET-developers/SKaiNET-iree-toolchain" \
      iree.version="${IREE_VERSION}"
ENV DEBIAN_FRONTEND=noninteractive \
    IREE_VERSION=${IREE_VERSION} \
    TARGET_TRIPLE=aarch64-linux-gnu

RUN apt-get update && apt-get install -y --no-install-recommends \
        git cmake ninja-build clang lld python3 ca-certificates curl file \
    && if [ "$(dpkg --print-architecture)" != "arm64" ]; then \
         apt-get install -y --no-install-recommends \
           gcc-aarch64-linux-gnu g++-aarch64-linux-gnu binutils-aarch64-linux-gnu; \
       fi \
    && rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch "${IREE_GIT_REF:-v${IREE_VERSION}}" https://github.com/iree-org/iree.git /iree
WORKDIR /iree
# Runtime-only: skip the heavy compiler-frontend submodules.
RUN git -c submodule.third_party/llvm-project.update=none \
        -c submodule.third_party/torch-mlir.update=none \
        -c submodule.third_party/stablehlo.update=none \
        submodule update --init --depth 1 --jobs 4

# Containers run as the invoking host user (bin/iree-run), so git must trust the
# root-owned source tree for submodule/rev-parse provenance queries.
RUN git config --system --add safe.directory '*'

COPY entrypoint.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/entrypoint.sh
ENTRYPOINT ["entrypoint.sh"]
CMD ["help"]
