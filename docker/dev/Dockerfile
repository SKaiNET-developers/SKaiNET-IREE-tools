# skainet/iree-dev — vendor base with the FULL IREE submodule tree (can build iree-compile
# from source). Only vendor layers that build compiler plugins need this. It is very large;
# build with `make dev` only when needed.
#
# Contract on top of skainet/iree-android's: full submodules at /opt/iree, ccache installed.
FROM ubuntu:24.04

ARG IREE_VERSION
# Git ref to clone; defaults to v${IREE_VERSION}. Candidates are tagged iree-<ver> (see versions.env).
ARG IREE_GIT_REF=
ARG NDK_VERSION
ARG ANDROID_API=29
RUN test -n "${IREE_VERSION}" && test -n "${NDK_VERSION}" \
 || { echo "IREE_VERSION and NDK_VERSION build-args required (use make)"; exit 1; }

LABEL org.opencontainers.image.title="skainet/iree-dev" \
      org.opencontainers.image.description="Full IREE source tree (compiler buildable) + Android NDK — vendor base (SKaiNET-iree-toolchain)" \
      org.opencontainers.image.source="https://github.com/SKaiNET-developers/SKaiNET-iree-toolchain" \
      iree.version="${IREE_VERSION}" \
      ndk.version="${NDK_VERSION}"
ENV DEBIAN_FRONTEND=noninteractive \
    IREE_VERSION=${IREE_VERSION} \
    NDK_VERSION=${NDK_VERSION} \
    ANDROID_NDK=/opt/android-ndk \
    ANDROID_API=${ANDROID_API}

RUN apt-get update && apt-get install -y --no-install-recommends \
        git cmake ninja-build clang lld ccache python3 python3-pip \
        ca-certificates curl unzip file \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL "https://dl.google.com/android/repository/android-ndk-${NDK_VERSION}-linux.zip" -o /tmp/ndk.zip \
    && unzip -q /tmp/ndk.zip -d /opt && rm /tmp/ndk.zip \
    && ln -s "/opt/android-ndk-${NDK_VERSION}" /opt/android-ndk

RUN git clone --depth 1 --branch "${IREE_GIT_REF:-v${IREE_VERSION}}" https://github.com/iree-org/iree.git /opt/iree \
    && cd /opt/iree \
    && git submodule update --init --depth 1 --recursive --jobs 4

WORKDIR /workspace
CMD ["/bin/bash"]
