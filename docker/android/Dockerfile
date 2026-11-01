# skainet/iree-android — IREE runtime cross-build environment for Android.
# Replaces: iree-android-runtime/iree-android-whisper (skainet-whisper-android),
# iree-android-arm64/iree-gpu (skainet-whisper), whisper-KMP's android-runtime image.
#
# Vendor-layer contract (docs/VENDOR_LAYERS.md): /iree source tree at v${IREE_VERSION}
# with runtime submodules initialized, ANDROID_NDK=/opt/android-ndk, cache mount points
# /iree/build-host and /iree/build-<abi>.
#
# Build via `make android` in the repo root (versions.env is authoritative).
FROM ubuntu:24.04

ARG IREE_VERSION
# Git ref to clone; defaults to v${IREE_VERSION}. Candidates are tagged iree-<ver> (see versions.env).
ARG IREE_GIT_REF=
ARG NDK_VERSION
ARG ANDROID_API=29
RUN test -n "${IREE_VERSION}" && test -n "${NDK_VERSION}" \
 || { echo "IREE_VERSION and NDK_VERSION build-args required (use make)"; exit 1; }

LABEL org.opencontainers.image.title="skainet/iree-android" \
      org.opencontainers.image.description="IREE runtime source tree + Android NDK cross-build env (SKaiNET-iree-toolchain)" \
      org.opencontainers.image.source="https://github.com/SKaiNET-developers/SKaiNET-iree-toolchain" \
      iree.version="${IREE_VERSION}" \
      ndk.version="${NDK_VERSION}"
ENV DEBIAN_FRONTEND=noninteractive \
    IREE_VERSION=${IREE_VERSION} \
    NDK_VERSION=${NDK_VERSION} \
    ANDROID_NDK=/opt/android-ndk \
    ANDROID_API=${ANDROID_API} \
    ADB_SERVER_SOCKET=tcp:host.docker.internal:5037

RUN apt-get update && apt-get install -y --no-install-recommends \
        git cmake ninja-build clang lld python3 ca-certificates curl unzip adb file \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL "https://dl.google.com/android/repository/android-ndk-${NDK_VERSION}-linux.zip" -o /tmp/ndk.zip \
    && unzip -q /tmp/ndk.zip -d /opt && rm /tmp/ndk.zip \
    && ln -s "/opt/android-ndk-${NDK_VERSION}" /opt/android-ndk

RUN git clone --depth 1 --branch "${IREE_GIT_REF:-v${IREE_VERSION}}" https://github.com/iree-org/iree.git /iree
WORKDIR /iree
# Runtime-only: skip the heavy compiler-frontend submodules.
RUN git -c submodule.third_party/llvm-project.update=none \
        -c submodule.third_party/torch-mlir.update=none \
        -c submodule.third_party/stablehlo.update=none \
        submodule update --init --depth 1 --jobs 4

COPY entrypoint.sh build-so.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/entrypoint.sh /usr/local/bin/build-so.sh
ENTRYPOINT ["entrypoint.sh"]
CMD ["help"]
