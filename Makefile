# All image builds go through here so versions.env stays the single source of truth.
include versions.env
export

REGISTRY ?= skainet

.PHONY: all compiler cuda android linux-arm64 dev verify verify-cli test-convert print-versions

all: compiler android

compiler:
	docker build \
	  --build-arg IREE_VERSION=$(IREE_VERSION) \
	  --build-arg IREE_PIP_FIND_LINKS=$(IREE_PIP_FIND_LINKS) \
	  -t $(REGISTRY)/iree-compiler:$(IREE_VERSION) \
	  docker/compiler

cuda:
	docker build \
	  --build-arg IREE_VERSION=$(IREE_VERSION) \
	  --build-arg IREE_PIP_FIND_LINKS=$(IREE_PIP_FIND_LINKS) \
	  --build-arg CUDA_VERSION=$(CUDA_VERSION) \
	  -f docker/compiler/Dockerfile.cuda \
	  -t $(REGISTRY)/iree-compiler:$(IREE_VERSION)-cuda \
	  docker/compiler

android:
	docker build \
	  --build-arg IREE_VERSION=$(IREE_VERSION) \
	  --build-arg IREE_GIT_REF=$(IREE_GIT_REF) \
	  --build-arg NDK_VERSION=$(NDK_VERSION) \
	  --build-arg ANDROID_API=$(ANDROID_API) \
	  -t $(REGISTRY)/iree-android:$(IREE_VERSION) \
	  docker/android

linux-arm64:
	docker build \
	  --build-arg IREE_VERSION=$(IREE_VERSION) \
	  --build-arg IREE_GIT_REF=$(IREE_GIT_REF) \
	  -t $(REGISTRY)/iree-linux-arm64:$(IREE_VERSION) \
	  docker/linux-arm64

# Vendor base with FULL submodules (can build iree-compile from source).
# Very large — only build when a proprietary vendor layer needs it.
dev:
	docker build \
	  --build-arg IREE_VERSION=$(IREE_VERSION) \
	  --build-arg IREE_GIT_REF=$(IREE_GIT_REF) \
	  --build-arg NDK_VERSION=$(NDK_VERSION) \
	  --build-arg ANDROID_API=$(ANDROID_API) \
	  -t $(REGISTRY)/iree-dev:$(IREE_VERSION) \
	  docker/dev

verify-cli:
	python3 -m unittest discover -s verify -p 'test_compiler_entrypoint.py' -v

verify: verify-cli
	verify/verify-vmfb.sh
	verify/verify-embedder-so.sh

# Pure-Python format logic (GGUF I2_S -> .irpa), no Docker/IREE dependency.
test-convert:
	cd convert && python3 -m unittest test_gguf_to_irpa -v

print-versions:
	@echo IREE_VERSION=$(IREE_VERSION) NDK_VERSION=$(NDK_VERSION) ANDROID_API=$(ANDROID_API) IREE_PIP_FIND_LINKS=$(IREE_PIP_FIND_LINKS) IREE_GIT_REF=$(IREE_GIT_REF)
